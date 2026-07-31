"""Microphone capture + voice-activity detection + endpointing, plus a
live 'is the user talking right now?' signal used for barge-in.

The VAD here is a simple energy gate so it runs with zero extra deps on day
one. Swap in silero-vad or webrtcvad later behind the same `is_speech()` call.

A1.5 half-duplex `suppress()` gate: kept as a fallback for setups without AEC.

A1.5 acoustic echo cancellation: `EchoCanceller` (Speex DSP) subtracts the
AI's own voice (fed in as a reference signal by KokoroTTS) from the captured
mic audio so the system works with laptop speakers — no headphones required.
The same shared instance is wired to BOTH ends of the audio path, in the
factory.
"""
import collections
import threading
import time
import numpy as np
import sounddevice as sd


class EchoCanceller:
    """Thin wrapper around speexdsp's acoustic echo canceller.

    The AI's voice plays through the speakers and bleeds into the mic. Without
    AEC, that bleed gets either (a) transcribed as phantom input or (b) trips
    self-barge-in. AEC fixes it by subtracting a predicted echo (the played
    signal passed through an adaptive estimate of the room/device impulse
    response) from the captured signal.

    Pipeline:
      KokoroTTS.play_audio(): feed_reference(samples)   ← the audio we play
      Microphone._on_audio():    process(captured)      ← removes the echo
    Single shared instance, created in factory, injected into both ends.
    """

    def __init__(self, frame_size: int, filter_length: int, sample_rate: int):
        # Imported here so the dep is only required when AEC is actually used.
        from speexdsp import EchoCanceller as _Speex
        self.frame_size = frame_size
        self.sample_rate = sample_rate
        self._aec = _Speex.create(frame_size, filter_length, sample_rate)
        # Reference queue holds float32 frames (frame_size each) at sample_rate.
        # KokoroTTS pushes whole sentences worth at play time; mic callback
        # drains one frame per captured frame. Bounded to keep memory finite
        # if TTS gets way ahead — drops oldest. ~2 s at 16 kHz / 256-sample
        # frames is plenty for the speex filter's working window.
        self._ref_q: "collections.deque[np.ndarray]" = collections.deque(maxlen=128)
        self._lock = threading.Lock()

    def feed_reference(self, samples_at_sr: np.ndarray) -> None:
        """Queue reference frames at the canceller's sample rate. Caller is
        responsible for resampling Kokoro's 24 kHz output to our 16 kHz mic
        rate before calling (see KokoroTTS._resample_for_aec)."""
        if samples_at_sr is None or len(samples_at_sr) == 0:
            return
        if samples_at_sr.dtype != np.float32:
            samples_at_sr = samples_at_sr.astype(np.float32)
        n = self.frame_size
        with self._lock:
            for i in range(0, len(samples_at_sr), n):
                chunk = samples_at_sr[i:i + n]
                if len(chunk) < n:
                    chunk = np.concatenate(
                        [chunk, np.zeros(n - len(chunk), dtype=np.float32)]
                    )
                self._ref_q.append(chunk)

    def process(self, captured: np.ndarray) -> np.ndarray:
        """Apply AEC to one captured frame, ONLY when reference audio is
        queued (i.e. the AI is currently speaking). When the queue is empty
        we pass the captured frame through unchanged.

        Why: Speex's adaptive filter learns the room's echo response while it
        sees reference + capture. Once converged, running process() with a
        SILENT reference and a LOUD capture (= user speaking, no TTS) makes
        the filter aggressively subtract part of the user's voice as if it
        were echo it had learned to cancel. Net effect: user speech gets
        eaten partway through long utterances. Bypass-when-no-ref keeps the
        cancellation honest — only active while there's something to cancel."""
        if len(captured) != self.frame_size:
            # Frame size mismatch — return original; caller should keep frame
            # sizes consistent. We avoid raising so a config drift doesn't
            # kill the audio thread.
            return captured
        with self._lock:
            ref = self._ref_q.popleft() if self._ref_q else None
        if ref is None:
            return captured  # no AI audio playing → no echo to cancel
        cap_i16 = (np.clip(captured, -1.0, 1.0) * 32767).astype(np.int16)
        ref_i16 = (np.clip(ref,      -1.0, 1.0) * 32767).astype(np.int16)
        cleaned_bytes = self._aec.process(cap_i16.tobytes(), ref_i16.tobytes())
        cleaned = np.frombuffer(cleaned_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        return cleaned

    def reset(self) -> None:
        """Drop any pending reference frames. Called at turn boundaries so
        a previous turn's TTS tail doesn't pollute the next turn's capture."""
        with self._lock:
            self._ref_q.clear()


def resolve_device(name_substr: str, kind: str):
    """Find a sounddevice device by case-insensitive substring on its name.
    kind ∈ {'input', 'output'}. Returns the device index, or None (== system
    default) when name_substr is empty/None. Raises with a helpful list if
    no match. This is why AirPods stop being a mystery."""
    if not name_substr:
        return None
    channels_key = "max_input_channels" if kind == "input" else "max_output_channels"
    devices = sd.query_devices()
    needle = name_substr.lower()
    for i, d in enumerate(devices):
        if d.get(channels_key, 0) > 0 and needle in d["name"].lower():
            return i
    available = ", ".join(
        d["name"] for d in devices if d.get(channels_key, 0) > 0
    )
    raise RuntimeError(
        f"No {kind} device matching '{name_substr}'. Available: {available}"
    )


def describe_device(index, kind: str) -> str:
    """Pretty-print whichever device a (possibly None) index resolves to."""
    if index is None:
        try:
            default = sd.default.device
            idx = default[0 if kind == "input" else 1] if isinstance(default, (list, tuple)) else default
            if idx is not None and idx >= 0:
                return f"{sd.query_devices(idx)['name']} (system default)"
        except Exception:
            pass
        return "system default"
    return sd.query_devices(index)["name"]


class SileroGate:
    """Neural speech gate (Silero VAD, ~0.9ms/chunk on CPU). The energy VAD
    accepts ANY loud sound — keyboard clatter, clicks, speaker echo — which
    is exactly the 'recording random sounds' failure on open speakers.
    Silero only fires on human speech. Used as a second gate on top of the
    cheap energy prefilter; keeps a small rolling buffer because Silero
    wants exactly 512 samples @16kHz per call (our frames are 480)."""

    def __init__(self, threshold: float = 0.5):
        import torch  # via sentence-transformers; no new heavy dep
        from silero_vad import load_silero_vad
        self._torch = torch
        self._model = load_silero_vad()
        self.threshold = threshold
        self._buf = np.zeros(0, dtype=np.float32)
        self._last_prob = 0.0

    def is_speech(self, frame: np.ndarray) -> bool:
        self._buf = np.concatenate([self._buf, frame.astype(np.float32)])
        while len(self._buf) >= 512:
            chunk, self._buf = self._buf[:512], self._buf[512:]
            with self._torch.no_grad():
                self._last_prob = float(
                    self._model(self._torch.from_numpy(chunk), 16000))
        return self._last_prob >= self.threshold

    def reset(self):
        self._buf = np.zeros(0, dtype=np.float32)
        self._last_prob = 0.0
        try:
            self._model.reset_states()
        except Exception:
            pass


class Microphone:
    def __init__(self, cfg, aec: "EchoCanceller | None" = None):
        a = cfg.section("audio")
        self.sr = a.get("sample_rate", 16000)
        self.frame_ms = a.get("frame_ms", 30)
        self.frame_len = int(self.sr * self.frame_ms / 1000)
        self.energy_threshold = a.get("vad_energy_threshold", 0.02)
        # During TTS, even with AEC the AI's voice leaves a small residual on
        # the cleaned signal. Multiply the threshold so only an actual user
        # voice (clearly louder than the residual) trips barge-in. Restored
        # to the normal threshold the moment TTS stops.
        self.tts_threshold_mul = a.get("vad_tts_threshold_mul", 2.0)
        self.silence_ms_to_end = a.get("silence_ms_to_end", 500)
        # When the transcript looks mid-thought (ends in "uh"/"and"/"have"…),
        # we extend the allowed silence to this before force-ending the turn.
        # Lets you pause to think without getting cut off, while complete
        # sentences still endpoint fast at silence_ms_to_end.
        self.continuation_silence_ms = a.get("continuation_silence_ms", 1800)
        self.min_speech_ms = a.get("min_speech_ms", 250)
        # How much audio to keep from BEFORE speech is detected (see the
        # pre-roll note in listen_utterance). 300 ms covers the detector lag.
        self.preroll_ms = a.get("preroll_ms", 300)
        # Hard cap on a single utterance — if continuous noise/echo keeps the
        # VAD triggered, end the turn anyway instead of hanging forever (the
        # "doesn't respond after the first turn" symptom on open speakers).
        self.max_utterance_ms = a.get("max_utterance_ms", 20000)
        # Debounce barge-in: require this many ms of sustained loud frames
        # before we declare the user is talking over the AI. Stops a single
        # noisy frame (click, breath, residual echo burst) from killing the reply.
        self.barge_in_min_ms = a.get("barge_in_min_ms", 300)
        self._barge_frames_needed = max(1, int(self.barge_in_min_ms / self.frame_ms))
        # How long you must go quiet before we consider you done talking
        # over her — long enough to span a natural pause mid-sentence.
        self._release_frames = max(1, int(
            a.get("barge_in_release_ms", 500) / self.frame_ms))
        self.input_device = resolve_device(a.get("input_device", ""), "input")
        # Optional AEC. When present, every captured frame is cleaned before
        # the energy gate looks at it — so the AI's own voice through the
        # speakers doesn't trip the VAD as 'user speaking'.
        self.aec = aec
        # Neural speech gate (default on): energy prefilters by loudness,
        # Silero confirms it's a human VOICE — kills typing/clicks/ambient
        # noise being 'heard' as speech. Graceful fallback to energy-only.
        self.silero = None
        if a.get("vad_engine", "silero") == "silero":
            try:
                self.silero = SileroGate(
                    threshold=float(a.get("silero_threshold", 0.5)))
                print("[ vad : silero neural gate active ]")
            except Exception as e:
                print(f"[ vad : silero unavailable ({e}) — energy-only ]")

        self._frames = collections.deque(maxlen=200)  # rolling recent frames
        self._lock = threading.Lock()
        self._stream = None
        self._user_speaking = threading.Event()
        self._suppress_input = threading.Event()
        self._tts_active = threading.Event()  # raises VAD threshold while AI talks
        # Raw samples of the last capture — the wake gate's speaker
        # verification needs the audio, not just the transcript.
        self.last_utterance = None
        self._loud_run = 0   # leaky loud-frame counter (see _on_audio)
        self._quiet_run = 0  # sustained-silence counter for release

    # ---- lifecycle ----
    def start(self):
        print(f"[ audio in : {describe_device(self.input_device, 'input')} ]")
        self._stream = sd.InputStream(
            samplerate=self.sr, channels=1, dtype="float32",
            blocksize=self.frame_len, callback=self._on_audio,
            device=self.input_device,
        )
        self._stream.start()

    def stop(self):
        if self._stream:
            self._stream.stop()
            self._stream.close()

    # ---- half-duplex gate (A1.5 opt-in fallback for speakers w/o AEC) ----
    def suppress(self):
        """Drop incoming frames + clear the speaking flag. Use while the AI
        is talking so its own voice doesn't loop back as input. Only needed
        when output bleeds into the mic (laptop speakers + no AEC); with
        AirPods or other isolated audio the debounced barge-in is enough."""
        self._suppress_input.set()
        self._user_speaking.clear()
        self._loud_run = 0
        with self._lock:
            self._frames.clear()

    def resume(self, preserve_frames: bool = False):
        """Lift the gate. By default discards anything captured while the AI
        spoke (its own voice through the mic). `preserve_frames=True` keeps
        the buffer — used after a barge-in so the words the user ALREADY said
        while interrupting aren't thrown away (full-duplex correctness)."""
        if not preserve_frames:
            with self._lock:
                self._frames.clear()
            self._user_speaking.clear()
            self._loud_run = 0
            self._quiet_run = 0
            if self.silero is not None:
                self.silero.reset()   # don't carry speech-probability across turns
        if self.aec is not None:
            self.aec.reset()  # drop any leftover reference frames between turns
        self._suppress_input.clear()

    # ---- callback feeds frames + maintains the live speaking flag ----
    def _on_audio(self, indata, frames, time_info, status):
        if self._suppress_input.is_set():
            return  # half-duplex: AI is speaking, ignore everything we hear
        frame = indata[:, 0].copy()
        # Echo-cancel BEFORE the energy gate sees it. If AEC isn't wired,
        # this is a no-op.
        if self.aec is not None:
            frame = self.aec.process(frame)
        speaking = self.is_speech(frame)
        # Debounced 'user is speaking' flag, with HYSTERESIS in both
        # directions. Requiring N strictly-consecutive speech frames was the
        # bug that made barge-in never fire: real speech dips below the gate
        # between syllables (and the gate is raised while the AI talks), so a
        # strict counter reset to zero constantly and never reached the
        # threshold. Instead the counter leaks down by one, tolerating the
        # micro-gaps inside a word while still rejecting isolated clicks.
        if speaking:
            self._loud_run += 1
            self._quiet_run = 0
            if self._loud_run >= self._barge_frames_needed:
                self._user_speaking.set()
        else:
            self._loud_run = max(0, self._loud_run - 1)
            self._quiet_run += 1
            # Once set, the flag is STICKY until a sustained silence. Clearing
            # it on the first quiet frame let it flicker between playback's
            # polls, so an interruption could be raised and dropped before
            # anything saw it.
            if self._quiet_run >= self._release_frames:
                self._user_speaking.clear()
        with self._lock:
            self._frames.append((frame, speaking))

    def is_speech(self, frame: np.ndarray) -> bool:
        rms = float(np.sqrt(np.mean(np.square(frame))) + 1e-9)
        threshold = self.energy_threshold
        if self._tts_active.is_set():
            threshold *= self.tts_threshold_mul
        if rms <= threshold:
            return False
        # Loud enough — but is it a human VOICE? (Silero must stay updated
        # every loud frame, so call it after the cheap energy gate passes.)
        if self.silero is not None:
            return self.silero.is_speech(frame)
        return True

    def tts_started(self) -> None:
        """Tell the mic the AI is about to speak. Raises the VAD threshold so
        AEC residual doesn't trip barge-in on its own; sustained loud user
        speech still wins."""
        self._tts_active.set()

    def tts_stopped(self) -> None:
        """Restore normal sensitivity once the AI is done talking."""
        self._tts_active.clear()
        self._loud_run = 0
        self._quiet_run = 0

    @property
    def user_speaking(self) -> threading.Event:
        """Instantaneous flag — used by the dialogue loop for barge-in."""
        return self._user_speaking

    # ---- capture one full utterance (blocking) ----
    def listen_utterance(self, on_frame=None, on_reset=None,
                         endpoint_check=None, abort_check=None, on_tick=None,
                         max_wait_s: float = None) -> np.ndarray:
        """Wait for speech to start, collect until a trailing silence, return
        the float32 audio of the utterance.

        on_frame(frame): called for each speech frame as it's collected. Used
            by streaming STT to transcribe in real time — the moment endpoint
            fires, the transcript is already (mostly) ready.
        on_reset(): called when an utterance turns out to be a blip (too short
            to be real speech) and we wipe and start over. Lets streaming STT
            reset its internal state so noise doesn't leak into the next turn.
        endpoint_check() -> bool: called ONCE when the normal silence window
            elapses. Return True to end the turn now; False to grant extended
            patience (user looks mid-thought). The dialogue layer wires this
            to a continuation-word check on the partial transcript.
        """
        silence_frames_to_end = int(self.silence_ms_to_end / self.frame_ms)
        extended_frames = int(self.continuation_silence_ms / self.frame_ms)
        min_speech_frames = int(self.min_speech_ms / self.frame_ms)

        collected = []
        in_speech = False
        trailing_silence = 0
        # Pre-roll: speech detection is inherently late (energy gate + silero's
        # 512-sample window + debounce ≈ 100-300 ms), so the FIRST words were
        # being thrown away. Keep a rolling tail and prepend it when speech
        # starts, exactly like a broadcast pre-roll buffer.
        preroll_len = max(1, int(self.preroll_ms / self.frame_ms))
        preroll = collections.deque(maxlen=preroll_len)
        limit = silence_frames_to_end   # current endpoint threshold (may extend)
        checked = False                 # endpoint_check is one-shot per pause
        wait_start = time.time()
        # Set True when we give up waiting for speech (max_wait_s) — lets the
        # dialogue layer run a context-aware "silence turn" instead of
        # blocking forever.
        self.last_wait_timed_out = False

        while True:
            # Abort while waiting for speech (e.g. UI typed a turn). Only
            # honoured before speech starts, so we never cut a live utterance.
            # Let the caller service its UI on every frame. _one_turn blocks
            # here for the whole listen cycle, so without this the ring only
            # repaints BETWEEN turns — which is precisely when nothing is
            # happening, and why waking looked like it did nothing.
            if on_tick is not None:
                try:
                    on_tick()
                except Exception:
                    pass
            if not in_speech and abort_check is not None:
                try:
                    if abort_check():
                        return np.zeros(0, dtype=np.float32)
                except Exception:
                    pass
            if (not in_speech and max_wait_s is not None
                    and time.time() - wait_start > max_wait_s):
                self.last_wait_timed_out = True
                self.last_wait_s = time.time() - wait_start
                return np.zeros(0, dtype=np.float32)
            frame, speaking = self._pop_next_frame()
            if frame is None:
                time.sleep(self.frame_ms / 1000)
                continue

            if not in_speech:
                if speaking:
                    in_speech = True
                    # Recover the audio captured just BEFORE detection fired.
                    collected = list(preroll) + [frame]
                    preroll.clear()
                    trailing_silence = 0
                    limit = silence_frames_to_end
                    checked = False
                    if on_frame is not None:
                        for f in collected:
                            try: on_frame(f)
                            except Exception: pass
                else:
                    preroll.append(frame)   # keep the last preroll_ms of audio
            else:
                collected.append(frame)
                if on_frame is not None:
                    try: on_frame(frame)
                    except Exception: pass
                # Hard cap: continuous noise/echo can keep `speaking` True
                # forever; bail with what we have so the loop never hangs.
                if len(collected) * self.frame_ms >= self.max_utterance_ms:
                    self.last_utterance = np.concatenate(collected)
                    return self.last_utterance
                if speaking:
                    # user resumed — reset patience back to normal
                    trailing_silence = 0
                    limit = silence_frames_to_end
                    checked = False
                else:
                    trailing_silence += 1
                    # First time we hit the normal window, ask whether the
                    # utterance looks complete. If not, extend patience once.
                    if (trailing_silence >= silence_frames_to_end
                            and not checked and endpoint_check is not None):
                        checked = True
                        try:
                            should_end = endpoint_check()
                        except Exception:
                            should_end = True
                        if not should_end:
                            limit = extended_frames  # be patient — mid-thought
                    if trailing_silence >= limit:
                        if len(collected) >= min_speech_frames:
                            self.last_utterance = np.concatenate(collected)
                            return self.last_utterance
                        # too short — treat as a blip, reset
                        in_speech = False
                        collected = []
                        trailing_silence = 0
                        limit = silence_frames_to_end
                        checked = False
                        if on_reset is not None:
                            try: on_reset()
                            except Exception: pass

    def _pop_next_frame(self):
        with self._lock:
            if self._frames:
                return self._frames.popleft()
        return (None, False)
