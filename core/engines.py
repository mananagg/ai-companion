"""Concrete engine implementations for Stage A1 (M4 / 16GB defaults).
Each is selected by name in config.yaml and built in factory.py, so swapping
any one of them never touches the dialogue logic.

NOTE: the mlx-lm API shifts between versions; if generation errors on import
or call, check the installed mlx-lm version and adjust the two marked lines.
"""
import os
import time
import json
import subprocess
import threading
from typing import Iterator, List, Dict

import numpy as np

from .interfaces import STTEngine, LLMEngine, TTSEngine, Memory
from .config import expand


# ----------------------------- STT -----------------------------
class FasterWhisperSTT(STTEngine):
    def __init__(self, cfg):
        from faster_whisper import WhisperModel
        f = cfg.section("stt", "faster_whisper")
        self.language = f.get("language", "en")
        # device="auto": on Apple Silicon this runs on CPU (CTranslate2 has no
        # Metal backend). small.en int8 is the latency/quality sweet spot here.
        # Upgrade path for GPU-speed STT: parakeet-mlx.
        self.model = WhisperModel(
            f.get("model", "small.en"),
            device="auto",
            compute_type=f.get("compute_type", "int8"),
        )

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        segments, _ = self.model.transcribe(
            audio.astype(np.float32), language=self.language, beam_size=1
        )
        return " ".join(seg.text for seg in segments).strip()


# ----------------------------- LLM -----------------------------
class MLXLLM(LLMEngine):
    def __init__(self, cfg):
        from mlx_lm import load
        m = cfg.section("llm", "mlx")
        self.max_tokens = m.get("max_tokens", 400)
        self.temperature = m.get("temperature", 0.7)
        self.model, self.tokenizer = load(m.get("model"))

    def stream(self, messages: List[Dict[str, str]]) -> Iterator[str]:
        from mlx_lm import stream_generate
        from mlx_lm.sample_utils import make_sampler  # <-- version-sensitive

        prompt = self.tokenizer.apply_chat_template(
            messages, add_generation_prompt=True, tokenize=False
        )
        sampler = make_sampler(temp=self.temperature)
        for resp in stream_generate(
            self.model, self.tokenizer, prompt,
            max_tokens=self.max_tokens, sampler=sampler,  # <-- version-sensitive
        ):
            yield resp.text


# ----------------------------- TTS -----------------------------
class MacSayTTS(TTSEngine):
    """Zero-dependency day-one voice via macOS `say`. Aborts mid-sentence when
    the user barges in. Upgrade path: Kokoro/Piper (low latency) then
    Chatterbox/Orpheus (expressive 'Her' voice)."""

    def __init__(self, cfg):
        s = cfg.section("tts", "mac_say")
        self.voice = s.get("voice", "Samantha")
        self.rate = s.get("rate", 190)

    def speak(self, text: str, barge_in: threading.Event) -> None:
        text = text.strip()
        if not text:
            return
        proc = subprocess.Popen(
            ["say", "-v", self.voice, "-r", str(self.rate), text]
        )
        while proc.poll() is None:
            if barge_in.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=0.5)
                except Exception:
                    proc.kill()
                return
            time.sleep(0.03)


# ----------------------------- Memory -----------------------------
class SimpleMemory(Memory):
    """Plaintext JSON conversation log. Stage A2 replaces this with an
    encrypted store + vector recall (see blueprint §8.3 and §8.7)."""

    def __init__(self, cfg):
        self.path = expand(cfg.get("memory", "path",
                                   default="~/.ai-companion/memory.json"))
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._msgs: List[Dict[str, str]] = []
        if os.path.exists(self.path):
            try:
                with open(self.path) as f:
                    self._msgs = json.load(f)
            except Exception:
                self._msgs = []

    def history(self) -> List[Dict[str, str]]:
        return list(self._msgs)

    def append(self, role: str, content: str) -> None:
        self._msgs.append({"role": role, "content": content})
        with open(self.path, "w") as f:
            json.dump(self._msgs, f, indent=2)
