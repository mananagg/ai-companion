"""Microphone capture + voice-activity detection + endpointing, plus a
live 'is the user talking right now?' signal used for barge-in.

The VAD here is a simple energy gate so it runs with zero extra deps on day
one. Swap in silero-vad or webrtcvad later behind the same `is_speech()` call.
"""
import collections
import threading
import time
import numpy as np
import sounddevice as sd


class Microphone:
    def __init__(self, cfg):
        a = cfg.section("audio")
        self.sr = a.get("sample_rate", 16000)
        self.frame_ms = a.get("frame_ms", 30)
        self.frame_len = int(self.sr * self.frame_ms / 1000)
        self.energy_threshold = a.get("vad_energy_threshold", 0.012)
        self.silence_ms_to_end = a.get("silence_ms_to_end", 700)
        self.min_speech_ms = a.get("min_speech_ms", 250)

        self._frames = collections.deque(maxlen=200)  # rolling recent frames
        self._lock = threading.Lock()
        self._stream = None
        self._user_speaking = threading.Event()

    # ---- lifecycle ----
    def start(self):
        self._stream = sd.InputStream(
            samplerate=self.sr, channels=1, dtype="float32",
            blocksize=self.frame_len, callback=self._on_audio,
        )
        self._stream.start()

    def stop(self):
        if self._stream:
            self._stream.stop()
            self._stream.close()

    # ---- callback feeds frames + maintains the live speaking flag ----
    def _on_audio(self, indata, frames, time_info, status):
        frame = indata[:, 0].copy()
        speaking = self.is_speech(frame)
        if speaking:
            self._user_speaking.set()
        else:
            self._user_speaking.clear()
        with self._lock:
            self._frames.append((frame, speaking))

    def is_speech(self, frame: np.ndarray) -> bool:
        rms = float(np.sqrt(np.mean(np.square(frame))) + 1e-9)
        return rms > self.energy_threshold

    @property
    def user_speaking(self) -> threading.Event:
        """Instantaneous flag — used by the dialogue loop for barge-in."""
        return self._user_speaking

    # ---- capture one full utterance (blocking) ----
    def listen_utterance(self) -> np.ndarray:
        """Wait for speech to start, collect until a trailing silence, return
        the float32 audio of the utterance."""
        silence_frames_to_end = int(self.silence_ms_to_end / self.frame_ms)
        min_speech_frames = int(self.min_speech_ms / self.frame_ms)

        collected = []
        in_speech = False
        trailing_silence = 0

        while True:
            frame, speaking = self._pop_next_frame()
            if frame is None:
                time.sleep(self.frame_ms / 1000)
                continue

            if not in_speech:
                if speaking:
                    in_speech = True
                    collected = [frame]
                    trailing_silence = 0
                # else: keep waiting for speech to begin
            else:
                collected.append(frame)
                if speaking:
                    trailing_silence = 0
                else:
                    trailing_silence += 1
                    if trailing_silence >= silence_frames_to_end:
                        if len(collected) >= min_speech_frames:
                            return np.concatenate(collected)
                        # too short — treat as a blip, reset
                        in_speech = False
                        collected = []

    def _pop_next_frame(self):
        with self._lock:
            if self._frames:
                return self._frames.popleft()
        return (None, False)
