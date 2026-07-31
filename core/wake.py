"""Wake word + speaker verification — always available, never always-listening.

Three stages, cheapest first, mirroring how Apple keeps Siri asleep:

  1. DETECTOR    Silero VAD (already in core/audio.py) says "that was speech".
                 Runs on every frame, locally, produces no transcript.
  2. VERIFIER    The captured utterance is transcribed LOCALLY and checked for
                 the wake phrase, then checked against the owner's enrolled
                 voiceprint. Still local; still no network, no LLM, no tokens.
  3. ACTIVATION  Only now does the turn become a real request that may reach a
                 model. The session stays awake for a while so follow-ups
                 don't need the phrase again, then falls back asleep.

Why this matters twice over:
  • PRIVACY — while asleep, your conversation is never transcribed to disk,
    never sent anywhere, never seen by a model. The only thing leaving stage 2
    is a boolean.
  • COST — an always-on companion that pipes every overheard sentence to a
    frontier API is unaffordable and creepy. This is the gate that makes
    "leave her running all day" viable.

Speaker verification here is TEXT-DEPENDENT: the phrase is fixed, so we
compare like-for-like audio rather than solving open-set speaker ID. That is
the same simplification "Hey Siri" makes, and it is what lets this work with
MFCC statistics instead of a large embedding model.

Honest limits: this is a solid first pass, not a security boundary. It will
reject most other voices and reliably accept yours, but a determined
impersonator or a recording of you can pass it. Treat it as "don't wake up for
the TV", not as authentication — the security cage (confirm-before-harm,
deny zones) is what actually protects destructive actions.
"""
import json
import os
import re
import time
from typing import List, Optional

import numpy as np


def _mfcc_stats(samples: np.ndarray, sr: int = 16000) -> Optional[np.ndarray]:
    """A fixed-length voiceprint for one utterance.

    Mean + std of MFCCs and their deltas. Cheap, no model download, and good
    enough for a fixed phrase. Normalised so loudness and mic distance don't
    dominate the comparison.
    """
    import librosa
    x = np.asarray(samples, dtype=np.float32).flatten()
    if x.size < sr // 4:                    # under 250ms — nothing to judge
        return None
    peak = float(np.max(np.abs(x)) or 0.0)
    if peak < 1e-4:
        return None
    x = x / peak                            # loudness-invariant
    m = librosa.feature.mfcc(y=x, sr=sr, n_mfcc=20)
    d = librosa.feature.delta(m)
    vec = np.concatenate([m.mean(1), m.std(1), d.mean(1), d.std(1)])
    n = float(np.linalg.norm(vec))
    return (vec / n) if n > 0 else None


def _cos(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b))              # both already unit-norm


def _fuzzy_contains(text: str, phrase: str, max_edits: int = 2) -> bool:
    """Does `text` contain `phrase`, allowing for STT mishearing?

    Whisper renders "hey myra" as "hey mira", "hey myrrh", "amira", "hey
    miata" — a literal match would reject the wake word most of the time,
    which is the difference between a feature and a demo. So: exact substring
    first, then a bounded edit-distance scan over word windows.
    """
    t = re.sub(r"[^a-z ]", " ", (text or "").lower())
    t = re.sub(r"\s+", " ", t).strip()
    p = re.sub(r"[^a-z ]", " ", (phrase or "").lower())
    p = re.sub(r"\s+", " ", p).strip()
    if not t or not p:
        return False
    if p in t:
        return True
    words = t.split()
    parts = p.split()
    span = len(parts)
    # People drop the "hey": "Myra, play some music" must wake her too. The
    # bare name gets a TIGHTER budget than the full phrase, because a single
    # short word is easy to collide with ("miata", "my rating").
    if len(parts) > 1:
        name = parts[-1]
        for w in words:
            if _edits(w, name) <= 1:
                return True
    # Compare each same-length window (and one word either side, since STT
    # drops or splits words) against the phrase.
    for width in {max(1, span - 1), span, span + 1}:
        for i in range(0, max(0, len(words) - width) + 1):
            if _edits(" ".join(words[i:i + width]), p) <= max_edits:
                return True
    return False


def _edits(a: str, b: str) -> int:
    """Levenshtein distance, iterative and small — these are short strings."""
    if a == b:
        return 0
    if not a or not b:
        return max(len(a), len(b))
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


class VoiceProfile:
    """The owner's enrolled voiceprints for the wake phrase."""

    def __init__(self, path: str):
        self.path = os.path.expanduser(path)
        self.vectors: List[np.ndarray] = []
        self.phrase = ""
        self.threshold = None
        self.load()

    def load(self) -> bool:
        if not os.path.exists(self.path):
            return False
        try:
            with open(self.path) as f:
                blob = json.load(f)
            self.phrase = blob.get("phrase", "")
            self.threshold = blob.get("threshold")   # calibrated at enrollment
            self.vectors = [np.asarray(v, dtype=np.float32)
                            for v in blob.get("vectors", [])]
            return bool(self.vectors)
        except Exception as e:
            print(f"[ wake: couldn't read voice profile ({e}) ]")
            return False

    def suggest_threshold(self, margin: float = 0.05) -> float:
        """Pick the accept threshold from THIS user's samples.

        A fixed constant can't work: how tightly a person's own repetitions
        cluster depends on their voice, their mic and their room. The tightest
        pair of enrolled samples is the realistic floor for "this is them", so
        sit just under it.
        """
        if len(self.vectors) < 2:
            return 0.70
        pairs = [_cos(a, b)
                 for i, a in enumerate(self.vectors)
                 for b in self.vectors[i + 1:]]
        # Cap at 0.90: enrollment happens in one sitting, in one position,
        # in one mood. Real day-to-day variation — a cold, standing further
        # away, talking faster — is wider than anything five back-to-back
        # takes can show, so a threshold derived purely from them would lock
        # the owner out. Better to accept a slightly wider band and let the
        # phrase requirement carry the rest.
        return round(max(0.50, min(0.90, min(pairs) - margin)), 3)

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path, "w") as f:
            json.dump({"phrase": self.phrase,
                       "vectors": [v.tolist() for v in self.vectors],
                       "threshold": self.suggest_threshold(),
                       "created": time.time()}, f)
        # 0600: a voiceprint is biometric-ish and belongs to the user alone.
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def enrolled(self) -> bool:
        return bool(self.vectors)

    def add(self, samples: np.ndarray, sr: int = 16000) -> bool:
        vec = _mfcc_stats(samples, sr)
        if vec is None:
            return False
        self.vectors.append(vec)
        return True

    def score(self, samples: np.ndarray, sr: int = 16000) -> float:
        """Best similarity against any enrolled sample, in [-1, 1]."""
        vec = _mfcc_stats(samples, sr)
        if vec is None or not self.vectors:
            return 0.0
        return max(_cos(vec, v) for v in self.vectors)

    def self_consistency(self) -> float:
        """How alike the enrolled samples are to each other. Used to warn when
        enrollment was noisy — a profile whose own samples disagree cannot
        discriminate anyone else either."""
        if len(self.vectors) < 2:
            return 1.0
        pairs = [_cos(a, b)
                 for i, a in enumerate(self.vectors)
                 for b in self.vectors[i + 1:]]
        return float(sum(pairs) / len(pairs)) if pairs else 1.0


class WakeGate:
    """Asleep until the phrase is heard in the owner's voice; awake for a
    while after, so a conversation doesn't need the phrase every turn."""

    def __init__(self, cfg):
        w = cfg.section("wake")
        self.enabled = bool(w.get("enabled", False))
        self.phrase = w.get("phrase", "hey myra")
        self.session_s = float(w.get("session_s", 45))
        self.verify_speaker = bool(w.get("verify_speaker", True))
        self.threshold = float(w.get("speaker_threshold", 0.72))
        self.max_edits = int(w.get("max_phrase_edits", 2))
        self.explain = bool(w.get("explain", True))
        from .config import expand
        self.profile = VoiceProfile(
            expand(w.get("profile_path", "~/.ai-companion/voiceprint.json")))
        if self.profile.threshold is not None:
            # Enrollment measured this against the real voice; trust it over
            # the config default.
            self.threshold = float(self.profile.threshold)
        self._awake_until = 0.0
        if self.enabled and self.verify_speaker and not self.profile.enrolled():
            print("[ wake: no voiceprint enrolled — phrase only. Run "
                  "'python run.py --enroll' to add speaker verification ]")

    # ---- state ----
    @property
    def awake(self) -> bool:
        return time.time() < self._awake_until

    def keep_awake(self) -> None:
        """Extend the session — called after every accepted turn."""
        self._awake_until = time.time() + self.session_s

    def sleep(self) -> None:
        self._awake_until = 0.0

    def allow(self, text: str, samples=None, sr: int = 16000) -> bool:
        """Should this utterance become a real turn?

        Returns True when we're mid-session, or when the wake phrase was said
        by the enrolled voice. Everything else is dropped before it can reach
        a model or the network.
        """
        if not self.enabled:
            return True
        if self.awake:
            self.keep_awake()
            return True
        if not _fuzzy_contains(text, self.phrase, self.max_edits):
            if self.explain:
                # Log EVERY rejection with what was actually heard. Without
                # this, "she didn't wake" is indistinguishable from "she never
                # heard anything", "she heard something else", and "the phrase
                # matcher is too strict" — three different bugs with the same
                # symptom, which is why this took several passes to pin down.
                print(f"[ wake: stayed asleep — heard {text[:60]!r} "
                      f"(no {self.phrase!r}) ]")
            return False
        if self.verify_speaker and self.profile.enrolled() and samples is not None:
            score = self.profile.score(samples, sr)
            if score < self.threshold:
                if self.explain:
                    print(f"[ wake: heard the phrase but the voice didn't "
                          f"match ({score:.2f} < {self.threshold:.2f}) ]")
                return False
            if self.explain:
                print(f"[ wake: {self.phrase!r} — voice matched "
                      f"({score:.2f}) ]")
        elif self.explain:
            print(f"[ wake: {self.phrase!r} heard ]")
        self.keep_awake()
        return True

    def strip_phrase(self, text: str) -> str:
        """Remove the wake phrase so "hey myra play music" is just a command."""
        out = re.sub(re.escape(self.phrase), " ", text or "",
                     flags=re.IGNORECASE)
        # Also drop a near-miss first word ("hey mira, ...") so STT slips
        # don't leave junk in front of the request.
        words = out.split()
        if words and _edits(re.sub(r"[^a-z]", "", words[0].lower()),
                            self.phrase.split()[-1]) <= self.max_edits:
            words = words[1:]
        return " ".join(words).strip(" ,.!?") or (text or "").strip()


def enroll(cfg, samples_wanted: int = 5) -> bool:
    """Interactive enrollment: say the wake phrase a few times.

    Deliberately records SEVERAL takes — one sample can't tell us how much a
    voice naturally varies, and that spread is exactly what sets the accept
    threshold. Also refuses to finish on a profile whose own samples disagree,
    because such a profile can't discriminate anyone else either.
    """
    from .audio import Microphone
    from .config import expand
    w = cfg.section("wake")
    phrase = w.get("phrase", "hey myra")
    path = expand(w.get("profile_path", "~/.ai-companion/voiceprint.json"))
    sr = int(cfg.get("audio", "sample_rate", default=16000))

    profile = VoiceProfile(path)
    profile.vectors = []                     # re-enrolling replaces, not appends
    profile.phrase = phrase

    print(f"\nVoice enrollment — say \"{phrase}\" {samples_wanted} times.")
    print("Speak normally, at the distance you'd actually use. Ctrl-C to abort.\n")
    mic = Microphone(cfg)
    mic.start()
    try:
        got = 0
        while got < samples_wanted:
            print(f"  [{got + 1}/{samples_wanted}] listening… say "
                  f"\"{phrase}\"", flush=True)
            audio = mic.listen_utterance()
            if audio is None or not len(audio):
                print("      didn't catch that — again")
                continue
            if profile.add(audio, sr):
                got += 1
                print("      got it")
            else:
                print("      too quiet or too short — again")
    except KeyboardInterrupt:
        print("\n[ enrollment cancelled — nothing saved ]")
        return False
    finally:
        mic.stop()

    consistency = profile.self_consistency()
    if consistency < 0.80:
        print(f"\n[ enrollment too inconsistent ({consistency:.2f}) — the "
              "samples don't sound like the same person. Usually background "
              "noise or a moving mic. Nothing saved; try again somewhere "
              "quieter. ]")
        return False
    profile.save()
    print(f"\nSaved to {path}")
    print(f"  consistency {consistency:.2f} · accept threshold "
          f"{profile.suggest_threshold():.2f}")
    print("Set  wake.enabled: true  in config.yaml to arm it.\n")
    return True
