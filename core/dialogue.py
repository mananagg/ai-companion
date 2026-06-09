"""Dialogue strategies — the swappable 'how the conversation flows' layer.

A1 ships StreamingPipelineEngine: a concurrent pipeline that starts speaking
each sentence as soon as the LLM produces it (so it talks before the full
answer exists) and aborts instantly when the user barges in.

FullDuplexEngine is the placeholder for the real frontier — a PersonaPlex /
Moshi-class speech-to-speech model that listens and speaks at the same time.
It implements the SAME interface, so it drops in without changing anything
above it.
"""
import re
import threading
import time
from typing import List, Tuple

from .interfaces import DialogueEngine, STTEngine, LLMEngine, TTSEngine, Memory

_SENTENCE_END = re.compile(r"(.+?[\.\!\?\n]+)", re.DOTALL)


def _flush_sentences(buf: str) -> Tuple[List[str], str]:
    """Pull complete sentences out of buf; return (sentences, remainder)."""
    sentences = []
    last = 0
    for m in _SENTENCE_END.finditer(buf):
        sentences.append(m.group(1).strip())
        last = m.end()
    return sentences, buf[last:]


class StreamingPipelineEngine(DialogueEngine):
    def __init__(self, mic, stt: STTEngine, llm: LLMEngine,
                 tts: TTSEngine, memory: Memory, persona: str, sample_rate: int):
        self.mic = mic
        self.stt = stt
        self.llm = llm
        self.tts = tts
        self.memory = memory
        self.persona = persona
        self.sr = sample_rate

    def run(self) -> None:
        self.mic.start()
        print("\n[ listening — speak naturally, Ctrl+C to quit ]\n")
        try:
            while True:
                self._one_turn()
        except KeyboardInterrupt:
            print("\n[ goodbye ]")
        finally:
            self.mic.stop()

    def _one_turn(self):
        audio = self.mic.listen_utterance()
        text = self.stt.transcribe(audio, self.sr)
        if not text:
            return
        print(f"you> {text}")
        self.memory.append("user", text)

        messages = [{"role": "system", "content": self.persona}] + self.memory.history()

        barge = self.mic.user_speaking
        barge.clear()  # ignore the tail of the user's own utterance
        speak_start = time.time()

        full, buf = "", ""
        interrupted = False
        print("ai > ", end="", flush=True)
        for piece in self.llm.stream(messages):
            full += piece
            buf += piece
            print(piece, end="", flush=True)
            sentences, buf = _flush_sentences(buf)
            for s in sentences:
                if self._barged(barge, speak_start):
                    interrupted = True
                    break
                self.tts.speak(s, barge)
                if barge.is_set():
                    interrupted = True
                    break
            if interrupted:
                break

        if not interrupted and buf.strip():
            self.tts.speak(buf.strip(), barge)

        print()
        self.memory.append("assistant", full.strip())

    @staticmethod
    def _barged(barge: threading.Event, speak_start: float) -> bool:
        # grace window so we don't trip on the user's trailing audio
        if time.time() - speak_start < 0.3:
            return False
        return barge.is_set()


class FullDuplexEngine(DialogueEngine):
    """Future: true concurrent listen+speak via a speech-to-speech model
    (NVIDIA PersonaPlex / Kyutai Moshi). Prefer a Thinker/Talker split so the
    LLM stays in text/hidden-state space and keeps tool-calling + memory.
    Implements DialogueEngine so it swaps in with zero changes upstream."""

    def __init__(self, *args, **kwargs):
        self._args = (args, kwargs)

    def run(self) -> None:
        raise NotImplementedError(
            "FullDuplexEngine is the Stage-A1.5+ upgrade. Wire a full-duplex "
            "S2S backend (PersonaPlex/Moshi) here once hardware allows."
        )
