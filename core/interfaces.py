"""The swap points. Every engine implements one of these ABCs, so any piece
(STT, LLM, TTS, the whole dialogue strategy, memory) can be replaced via
config without touching the rest. This is the no-hardcoding principle as code."""
from abc import ABC, abstractmethod
from typing import Iterator, List, Dict
import threading
import numpy as np


class STTEngine(ABC):
    @abstractmethod
    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        """Blocking. Float32 mono audio in [-1, 1] -> text."""


class LLMEngine(ABC):
    @abstractmethod
    def stream(self, messages: List[Dict[str, str]]) -> Iterator[str]:
        """Yield tokens/pieces as they generate, so we can speak before the
        full answer exists."""


class TTSEngine(ABC):
    @abstractmethod
    def speak(self, text: str, barge_in: threading.Event) -> None:
        """Blocking speak of one chunk. Must abort promptly if barge_in is set
        (the user started talking over it)."""


class Memory(ABC):
    @abstractmethod
    def history(self) -> List[Dict[str, str]]:
        ...

    @abstractmethod
    def append(self, role: str, content: str) -> None:
        ...


class DialogueEngine(ABC):
    """The conversation strategy. A1 ships StreamingPipelineEngine; a future
    FullDuplexEngine (PersonaPlex/Moshi-class) implements the same interface."""

    @abstractmethod
    def run(self) -> None:
        """Run the conversation loop until interrupted."""
