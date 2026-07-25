"""The swap points. Every engine implements one of these ABCs, so any piece
(STT, LLM, TTS, the whole dialogue strategy, memory) can be replaced via
config without touching the rest. This is the no-hardcoding principle as code."""
from abc import ABC, abstractmethod
from typing import Iterator, List, Dict
import threading
import numpy as np


class STTEngine(ABC):
    # Subclasses set True if they implement start_stream/add_frame/end_stream.
    # Dialogue checks this and picks the streaming path when available.
    supports_streaming: bool = False

    @abstractmethod
    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        """Blocking, one-shot. Float32 mono audio in [-1, 1] -> text.
        Always implemented; used as the non-streaming fallback."""

    # ---- optional streaming API ----
    # Streaming lets STT transcribe WHILE the user is still speaking, so by
    # the time endpointing fires there's no STT latency left to pay. Default
    # implementations are no-ops; non-streaming engines (e.g. faster-whisper)
    # leave them alone and the dialogue layer falls back to transcribe().
    def start_stream(self) -> None:
        """Begin a streaming session. Frames will arrive via add_frame()."""
        pass

    def add_frame(self, frame: np.ndarray) -> None:
        """Push one captured frame into the live transcription. Called from
        the dialogue main thread as the mic collects speech frames."""
        pass

    def partial_text(self) -> str:
        """Best-effort transcript SO FAR, mid-stream. Used for semantic
        endpointing (decide whether the user is mid-thought). Empty string
        if the engine can't produce partials."""
        return ""

    def end_stream(self) -> str:
        """Close the session and return the final transcript."""
        return ""


class LLMEngine(ABC):
    @abstractmethod
    def stream(self, messages: List[Dict[str, str]],
               tools: list | None = None) -> Iterator[str]:
        """Yield tokens/pieces as they generate, so we can speak before the
        full answer exists. `tools` is an optional list of OpenAI-style
        function schemas; engines that support native tool-calling render
        them into the chat template, others may ignore them."""


class TTSEngine(ABC):
    """Split into synth + play_audio so the dialogue layer can pipeline:
    synthesize sentence N+1 while sentence N is still playing. Engines that
    can't separate them (e.g. a fork-and-go `say` subprocess) implement them
    trivially — `synth` returns a token, `play_audio` does the real work."""

    @abstractmethod
    def synth(self, text: str, speed: float = None,
              voice_settings: dict = None):
        """Synthesize `text` into an opaque artifact (audio buffer, text token,
        whatever the engine needs). Return None for empty / unspeakable input.
        `speed` is an optional pace override and `voice_settings` an optional
        expressive-character override (A4.5 affect→voice); engines that
        can't vary them ignore them. The dialogue layer passes the returned value
        straight back to play_audio() — it never inspects it."""

    @abstractmethod
    def play_audio(self, audio, barge_in: threading.Event) -> None:
        """Blocking. Play the artifact returned by synth(). Must abort promptly
        if barge_in is set (the user started talking over it)."""

    def speak(self, text: str, barge_in: threading.Event) -> None:
        """Convenience: synth + play in one call. Pipelined dialogues won't
        use this; non-pipelined or simple paths can."""
        if barge_in.is_set():
            return
        audio = self.synth(text)
        if audio is None or barge_in.is_set():
            return
        self.play_audio(audio, barge_in)


class Memory(ABC):
    @abstractmethod
    def history(self) -> List[Dict[str, str]]:
        """All turns in chronological order. Legacy shape; for new code prefer
        recent_turns() so context size stays bounded."""

    @abstractmethod
    def append(self, role: str, content: str) -> None:
        """Record one user/assistant turn."""

    # ---- A2 additions: explicit recency + semantic recall ----
    # Default implementations are intentionally cheap so SimpleMemory keeps
    # working — SQLiteMemory overrides both with SQL + numpy.
    def recent_turns(self, n: int = 10) -> List[Dict[str, str]]:
        """Most recent n turns in chronological order. Default = tail of history()."""
        return self.history()[-n:]

    def relevant_turns(self, query: str, k: int = 5) -> List[Dict[str, str]]:
        """Top-K turns most semantically similar to `query`. Default returns
        nothing — only engines with an embedding index implement real recall."""
        return []


class DialogueEngine(ABC):
    """The conversation strategy. A1 ships StreamingPipelineEngine; a future
    FullDuplexEngine (PersonaPlex/Moshi-class) implements the same interface."""

    @abstractmethod
    def run(self) -> None:
        """Run the conversation loop until interrupted."""
