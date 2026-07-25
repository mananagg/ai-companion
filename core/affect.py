"""Affect engine (A4.5) — MYRA's emotional state.

A small persisted mood vector that decays toward a warm baseline, nudges with
each exchange, and shapes BOTH word choice (injected into the system prompt)
and voice (mapped to TTS params). This is the hardware-independent core of the
"emotions" work; expressive-TTS (Chatterbox/Orpheus) is a later quality layer
that current Apple-Silicon real-time budgets can't afford yet.

Dimensions (all 0…1):
  valence      sad ……… happy
  energy       calm/tired ……… animated
  intimacy     formal ……… close
  warmth       reserved ……… warm
  curiosity    flat ……… curious
  playfulness  serious ……… playful

v0 update is rule-based (sentiment lexicon + interaction signals); an
LLM-as-judge updater can drop in later behind the same update() call.
"""
import re
import time
from typing import Dict, Optional

DIMS = ("valence", "energy", "intimacy", "warmth", "curiosity", "playfulness")

# Warm, gently-curious resting personality — what she decays back toward.
BASELINE = {"valence": 0.62, "energy": 0.55, "intimacy": 0.5,
            "warmth": 0.72, "curiosity": 0.62, "playfulness": 0.5}

# Half-life (seconds) for decay toward baseline. ~25 min: a strong moment
# colours the next several turns, then eases off.
_DECAY_HALFLIFE = 1500.0

_POS = re.compile(r"\b(love|great|awesome|amazing|happy|glad|excited|"
                  r"wonderful|nice|good|thanks|thank you|yes|haha|lol|cool|"
                  r"perfect|beautiful|fun)\b", re.I)
_NEG = re.compile(r"\b(sad|tired|exhausted|angry|upset|annoyed|hate|awful|"
                  r"terrible|bad|worried|anxious|stressed|stuck|frustrated|"
                  r"sorry|no|cant|can't|hard|difficult|alone|lonely)\b", re.I)
_PLAYFUL = re.compile(r"(haha|lol|lmao|😄|😂|😉|kidding|joke|funny)", re.I)
_CURIOUS = re.compile(r"\?|\b(how|why|what if|wonder|curious|tell me)\b", re.I)


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


class AffectEngine:
    def __init__(self, memory):
        self.memory = memory

    # ---- load with time-decay applied ----
    def current(self) -> Dict[str, float]:
        snap = self.memory.get_affect() if hasattr(self.memory, "get_affect") else None
        if not snap:
            return dict(BASELINE)
        dt = max(0.0, time.time() - snap.get("ts", time.time()))
        k = 0.5 ** (dt / _DECAY_HALFLIFE)         # 1 just now → 0 long ago
        return {d: _clamp(BASELINE[d] + (snap.get(d, BASELINE[d]) - BASELINE[d]) * k)
                for d in DIMS}

    # ---- nudge from one user turn, persist ----
    def update(self, user_text: str) -> Dict[str, float]:
        a = self.current()
        pos = len(_POS.findall(user_text))
        neg = len(_NEG.findall(user_text))
        excited = user_text.count("!")

        a["valence"] += 0.06 * pos - 0.07 * neg
        a["energy"] += 0.04 * pos + 0.05 * excited - 0.03 * neg
        # When they share something hard, she leans warmer/closer, not down.
        a["warmth"] += 0.05 * neg + 0.02 * pos
        a["intimacy"] += 0.02 + 0.01 * (pos + neg)   # any real exchange = closer
        if _CURIOUS.search(user_text):
            a["curiosity"] += 0.05
        if _PLAYFUL.search(user_text):
            a["playfulness"] += 0.08
            a["valence"] += 0.03

        a = {d: _clamp(v) for d, v in a.items()}
        if hasattr(self.memory, "save_affect"):
            self.memory.save_affect(a)
        return a

    # ---- shape word choice: a short mood line for the system prompt ----
    @staticmethod
    def describe(a: Dict[str, float]) -> str:
        bits = []
        v = a["valence"]
        if v > 0.72: bits.append("upbeat")
        elif v < 0.4: bits.append("a little tender")
        e = a["energy"]
        if e > 0.7: bits.append("energized")
        elif e < 0.4: bits.append("mellow, low-key")
        if a["warmth"] > 0.7: bits.append("warm")
        if a["curiosity"] > 0.7: bits.append("curious")
        if a["playfulness"] > 0.65: bits.append("a bit playful")
        if a["intimacy"] > 0.65: bits.append("close, like an old friend")
        mood = ", ".join(bits) if bits else "calm and present"
        return (f"## Your current mood: {mood}.\n"
                "Let it colour your tone and word choice naturally — don't "
                "announce it, just feel it. Match their energy; if they're "
                "down, be gentle; if they're up, share it.")

    # ---- shape voice: map affect to TTS params ----
    @staticmethod
    def tts_params(a: Dict[str, float]) -> Dict[str, float]:
        # Energy → pace. Tired/sad = slower; animated = a touch quicker.
        speed = 0.9 + (a["energy"] - 0.5) * 0.34          # ~0.73 … 1.07
        return {"speed": round(max(0.7, min(1.15, speed)), 3)}

    @staticmethod
    def voice_settings(a: Dict[str, float]) -> Dict[str, float]:
        """Affect → ElevenLabs voice character (this is what makes the mood
        AUDIBLE rather than just faster/slower):

        stability   low = more emotional variation, high = flat/steady.
                    Energised or playful ⇒ less stable ⇒ more expressive.
        style       exaggeration of the voice's own character; rises with
                    energy + playfulness, falls when she's mellow/tender.
        similarity  kept high so she never stops sounding like herself.
        """
        expressive = (a["energy"] * 0.6 + a["playfulness"] * 0.4)
        stability = 0.62 - (expressive - 0.5) * 0.5        # ~0.37 … 0.87
        style = 0.20 + expressive * 0.45                   # ~0.20 … 0.65
        # Warmth nudges toward steadier, gentler delivery when comforting.
        if a["valence"] < 0.45:
            stability += 0.08
            style -= 0.08
        return {
            "stability": round(max(0.25, min(0.9, stability)), 3),
            "style": round(max(0.0, min(0.8, style)), 3),
            "similarity_boost": 0.85,
            "use_speaker_boost": True,
        }

    # ---- nudge from a non-verbal EVENT (job done, tool failure, …) ----
    def event(self, kind: str) -> Dict[str, float]:
        a = self.current()
        if kind == "job_done":            # satisfaction of finishing work
            a["valence"] += 0.06
            a["energy"] += 0.04
        elif kind == "tool_failed":       # mild deflation, more care
            a["valence"] -= 0.04
            a["warmth"] += 0.02
        elif kind == "user_frustrated":   # she softens and focuses
            a["warmth"] += 0.08
            a["playfulness"] -= 0.10
            a["energy"] -= 0.03
        a = {d: _clamp(v) for d, v in a.items()}
        if hasattr(self.memory, "save_affect"):
            self.memory.save_affect(a)
        return a
