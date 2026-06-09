"""Builds the running system from config. Engines are looked up by name in
registries, so adding/swapping an implementation is a one-line registry entry
plus a config change — never edits to the dialogue logic."""
from .config import Config
from .audio import Microphone
from .personality import load_persona
from .engines import FasterWhisperSTT, MLXLLM, MacSayTTS, SimpleMemory
from .dialogue import StreamingPipelineEngine, FullDuplexEngine

STT_REGISTRY = {"faster_whisper": FasterWhisperSTT}
LLM_REGISTRY = {"mlx": MLXLLM}
TTS_REGISTRY = {"mac_say": MacSayTTS}
MEMORY_REGISTRY = {"simple": SimpleMemory}
DIALOGUE_REGISTRY = {
    "streaming_pipeline": StreamingPipelineEngine,
    "full_duplex": FullDuplexEngine,
}


def _pick(registry, name, kind):
    if name not in registry:
        raise ValueError(
            f"Unknown {kind} engine '{name}'. Options: {list(registry)}"
        )
    return registry[name]


def build_dialogue(cfg: Config):
    stt = _pick(STT_REGISTRY, cfg.get("stt", "engine"), "STT")(cfg)
    llm = _pick(LLM_REGISTRY, cfg.get("llm", "engine"), "LLM")(cfg)
    tts = _pick(TTS_REGISTRY, cfg.get("tts", "engine"), "TTS")(cfg)
    memory = _pick(MEMORY_REGISTRY, cfg.get("memory", "engine"), "memory")(cfg)
    persona = load_persona()
    mic = Microphone(cfg)
    sr = cfg.get("audio", "sample_rate", default=16000)

    dialogue_cls = _pick(DIALOGUE_REGISTRY, cfg.get("dialogue", "engine"), "dialogue")
    return dialogue_cls(mic, stt, llm, tts, memory, persona, sr)
