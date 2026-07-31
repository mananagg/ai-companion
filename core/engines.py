"""Concrete engine implementations for Stage A1 (M4 / 16GB defaults).
Each is selected by name in config.yaml and built in factory.py, so swapping
any one of them never touches the dialogue logic.

NOTE: the mlx-lm API shifts between versions; if generation errors on import
or call, check the installed mlx-lm version and adjust the two marked lines.
"""
import os
import re
import time
import json
import subprocess
import threading
from typing import Iterator, List, Dict

import numpy as np
import sounddevice as sd

from .interfaces import STTEngine, LLMEngine, TTSEngine, Memory
from .config import expand
from .audio import resolve_device, describe_device

# Kokoro model releases live here. Pinned to v1.0 — bump in config if needed.
_KOKORO_MODEL_URL = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/"
    "model-files-v1.0/kokoro-v1.0.onnx"
)
_KOKORO_VOICES_URL = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/"
    "model-files-v1.0/voices-v1.0.bin"
)

# Phrases Whisper compulsively emits on near-silent / ambient audio. If the
# entire transcription is one of these (normalized) we treat the utterance as
# nothing said. Extend as needed; this is the cheapest fix for the long tail.
_WHISPER_HALLUCINATIONS = {
    "", ".", "...", "you", "thank you", "thanks", "thanks for watching",
    "thanks for watching!", "bye", "bye.", "bye!", "okay", "ok", "uh", "um",
    "thank you.", "thanks.", "please subscribe", "subscribe",
}


def _looks_like_whisper_hallucination(text: str) -> bool:
    norm = text.lower().strip().strip(".,!? ")
    return norm in _WHISPER_HALLUCINATIONS


def _device_rate(device) -> int:
    """Native sample rate of the output device. Playing 24 kHz into a 48 kHz
    device makes CoreAudio resample per clip, which crackles on built-in
    speakers — so we upsample ourselves once, cleanly."""
    try:
        info = sd.query_devices(device if device is not None else None,
                                kind="output")
        return int(info.get("default_samplerate") or 48000)
    except Exception:
        return 48000


def _match_device_rate(samples: np.ndarray, sr: int, target_sr: int):
    """Resample to the device rate (polyphase; 24k→48k is an exact 2x)."""
    if target_sr == sr or target_sr <= 0:
        return samples, sr
    try:
        from math import gcd
        from scipy.signal import resample_poly
        g = gcd(int(sr), int(target_sr))
        out = resample_poly(samples, target_sr // g, sr // g)
        return out.astype(np.float32), target_sr
    except Exception:
        return samples, sr


class WhisperMLXSTT(STTEngine):
    """OpenAI Whisper large-v3-turbo via MLX (Metal-accelerated). Markedly
    more accurate than Parakeet 0.6B on proper nouns / hard words, at higher
    latency (~RTF 0.2-0.4 on M4). Batch-only (no streaming): full utterance
    in, text out — which is exactly what we want for accuracy."""

    supports_streaming = False

    def __init__(self, cfg):
        import mlx_whisper  # noqa: F401  (import-time check)
        w = cfg.section("stt", "whisper_mlx")
        self.repo = w.get("model", "mlx-community/whisper-large-v3-turbo")
        self.language = w.get("language", "en")
        # Shortest clip worth transcribing. Below this it's a click or a
        # breath, and Whisper answers those with "Thank you." hallucinations.
        self.min_seconds = float(w.get("min_seconds", 0.4))
        self._mlx_whisper = __import__("mlx_whisper")
        # Warm the model so the first real utterance isn't slow.
        try:
            self._mlx_whisper.transcribe(
                np.zeros(8000, dtype=np.float32),
                path_or_hf_repo=self.repo, language=self.language)
        except Exception:
            pass

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        if len(audio) / float(sample_rate) < self.min_seconds:
            return ""
        r = self._mlx_whisper.transcribe(
            audio.astype(np.float32), path_or_hf_repo=self.repo,
            language=self.language)
        text = (r.get("text") or "").strip()
        return "" if _looks_like_whisper_hallucination(text) else text


# ----------------------------- STT -----------------------------
class FasterWhisperSTT(STTEngine):
    def __init__(self, cfg):
        from faster_whisper import WhisperModel
        f = cfg.section("stt", "faster_whisper")
        self.language = f.get("language", "en")
        # device="auto": on Apple Silicon this runs on CPU (CTranslate2 has no
        # Metal backend). small.en int8 is the latency/quality sweet spot here.
        # Upgrade path for GPU-speed STT: parakeet-mlx.
        self.vad_filter = bool(f.get("vad_filter", True))
        self.no_speech_threshold = float(f.get("no_speech_threshold", 0.6))
        self.min_seconds = float(f.get("min_seconds", 0.4))
        self.model = WhisperModel(
            f.get("model", "small.en"),
            device="auto",
            compute_type=f.get("compute_type", "int8"),
        )
        # int8 mel computation trips benign divide-by-zero/overflow warnings
        # in numpy on quiet frames. They say nothing actionable and flood a
        # voice console, so silence just these.
        import warnings as _w
        _w.filterwarnings("ignore", category=RuntimeWarning,
                          module="faster_whisper.feature_extractor")
        np.seterr(divide="ignore", over="ignore", invalid="ignore")

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        # Bail on near-silent blips before they ever reach Whisper — they're
        # the #1 source of "Thank you." / "Bye." hallucinations.
        if len(audio) / float(sample_rate) < 0.4:
            return ""
        segments, _ = self.model.transcribe(
            audio.astype(np.float32),
            language=self.language,
            beam_size=1,
            # These default to PRECISION, which is right for the main engine:
            # dropping marginal audio is what stops "Thank you." hallucinations.
            # A wake detector wants the opposite — missing the phrase is fatal,
            # while a spurious transcript is harmless because the fuzzy matcher
            # simply won't match it. Hence config-driven, with the wake profile
            # setting them permissively.
            vad_filter=self.vad_filter,
            vad_parameters=dict(min_silence_duration_ms=300),
            no_speech_threshold=self.no_speech_threshold,
            # Don't carry transcript context across calls; that's what makes
            # Whisper repeat the same hallucination forever once it gets stuck.
            condition_on_previous_text=False,
        )
        text = " ".join(seg.text for seg in segments).strip()
        if _looks_like_whisper_hallucination(text):
            return ""
        return text


class ParakeetMLXSTT(STTEngine):
    """NVIDIA Parakeet-TDT via MLX. Runs natively on Apple Silicon and
    transcribes a 5-second clip in ~50-200 ms on M4 — vs ~500-1000 ms for
    faster-whisper on CPU. Same audio in, plain text out.

    Implements streaming: frames are fed into transcribe_stream() AS the
    user is speaking, so when endpointing fires the transcript is already
    (mostly) done. STT-at-endpoint latency drops to ~50ms instead of ~300ms.
    """

    supports_streaming = True

    def __init__(self, cfg):
        from parakeet_mlx import from_pretrained
        p = cfg.section("stt", "parakeet_mlx")
        model_name = p.get("model", "mlx-community/parakeet-tdt-0.6b-v3")
        self.model = from_pretrained(model_name)
        # Parakeet emits a 16 kHz log-mel; if the mic sample rate ever differs
        # we'd need to resample. Keep it simple and assert it matches.
        self._expected_sr = getattr(
            getattr(self.model, "preprocessor_config", None),
            "sample_rate", 16000,
        )
        # Pre-warm: the first transcribe() pays a one-time MLX kernel
        # compilation cost (~1 s on M4). Burn it now with a throwaway silent
        # clip so the user's first real utterance gets the steady-state
        # ~RTF 0.1 latency instead of the cold ~1.3 s.
        try:
            import mlx.core as mx
            warm = mx.array(np.zeros(self._expected_sr // 2, dtype=np.float32))
            with self.model.transcribe_stream() as tr:
                tr.add_audio(warm)
                _ = tr.result
        except Exception:
            pass  # warmup is best-effort; never block startup on it

        # Streaming state — only one stream open at a time. Held across
        # start_stream / add_frame / end_stream calls.
        self._stream_ctx = None
        self._transcriber = None
        # Streaming batches mic frames internally before flushing to Parakeet.
        # Parakeet's streaming API has heavy per-call overhead — flushing per
        # 30 ms frame runs at ~9× real-time (unusable). Flushing per ~500 ms
        # gives RTF ~0.3 (comfortable) at the cost of ~500 ms granularity in
        # partial transcripts (we don't surface partials anyway, so no UX hit).
        self._stream_chunk_ms = int(p.get("stream_chunk_ms", 500))
        self._stream_chunk_samples = int(
            self._expected_sr * self._stream_chunk_ms / 1000
        )
        # Smaller context_size = faster per-call; default (256,256) is what
        # the API picks. (64,64) was the empirical sweet spot for live use.
        self._stream_context_size = tuple(p.get("stream_context_size", [64, 64]))
        self._stream_buf: list = []
        self._stream_buf_len = 0
        self._full_audio: list = []

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        if len(audio) / float(sample_rate) < 0.4:
            return ""
        if sample_rate != self._expected_sr:
            # Parakeet's preprocessor is fixed-rate. Mic is 16 kHz in our
            # config so this normally matches. If you change audio.sample_rate
            # in config.yaml, you'd need to resample here.
            raise ValueError(
                f"mic sr={sample_rate} != parakeet sr={self._expected_sr}; "
                f"set audio.sample_rate: {self._expected_sr} in config.yaml"
            )
        import mlx.core as mx
        # Use the streaming context one-shot: feed the entire utterance, read
        # the result, exit. Sidesteps transcribe(path) which shells out to
        # ffmpeg to decode WAVs — we already have raw float32 here, no need.
        # This is also the on-ramp to true streaming STT (Step 11): we'll
        # call add_audio() incrementally as mic frames arrive instead.
        audio_mx = mx.array(audio.astype(np.float32))
        with self.model.transcribe_stream() as transcriber:
            transcriber.add_audio(audio_mx)
            result = transcriber.result
        text = (getattr(result, "text", "") or "").strip()
        if _looks_like_whisper_hallucination(text):
            return ""
        return text

    # ---- streaming API: transcribe WHILE the user is still speaking ----
    def start_stream(self) -> None:
        # Defensive: if a previous stream was abandoned (e.g. exception in the
        # dialogue loop), close it before opening a new one.
        if self._stream_ctx is not None:
            try:
                self._stream_ctx.__exit__(None, None, None)
            except Exception:
                pass
        self._stream_ctx = self.model.transcribe_stream(
            context_size=self._stream_context_size,
        )
        self._transcriber = self._stream_ctx.__enter__()
        self._stream_buf = []
        self._stream_buf_len = 0
        self._full_audio = []          # complete utterance, for accurate final pass

    def add_frame(self, frame: np.ndarray) -> None:
        if self._transcriber is None:
            return
        f = frame.astype(np.float32)
        # Keep the raw audio: streaming gives a fast partial for endpointing,
        # but the FINAL transcript is re-run over the whole utterance with full
        # context (far more accurate — small streaming context loses words).
        self._full_audio.append(f)
        self._stream_buf.append(f)
        self._stream_buf_len += len(f)
        if self._stream_buf_len >= self._stream_chunk_samples:
            self._flush_stream_buf()

    def _flush_stream_buf(self) -> None:
        if not self._stream_buf or self._transcriber is None:
            return
        import mlx.core as mx
        chunk = np.concatenate(self._stream_buf)
        self._transcriber.add_audio(mx.array(chunk))
        self._stream_buf = []
        self._stream_buf_len = 0

    def partial_text(self) -> str:
        """Transcript so far, mid-stream. Flushes the pending frame buffer
        first so the very latest words are included, then reads the live
        result. Cheap enough to call at each endpoint check (~once/700ms)."""
        if self._transcriber is None:
            return ""
        try:
            self._flush_stream_buf()
            return (getattr(self._transcriber.result, "text", "") or "").strip()
        except Exception:
            return ""

    def end_stream(self) -> str:
        if self._transcriber is None:
            return ""
        full = self._full_audio
        try:
            try:
                self._stream_ctx.__exit__(None, None, None)
            except Exception:
                pass
        finally:
            self._stream_ctx = None
            self._transcriber = None
            self._stream_buf = []
            self._stream_buf_len = 0
            self._full_audio = []
        if not full:
            return ""
        # Accurate final pass: full-context transcription over the whole
        # utterance, not the chunked streaming result.
        return self.transcribe(np.concatenate(full), self._expected_sr)


# ----------------------------- LLM -----------------------------
_SPECIAL_TOKEN = re.compile(r"<\|\w+\|>")


def _cut_at_special(piece: str):
    """(text_before_marker, should_stop). The 4-bit model occasionally sails
    past its real stop token, emits <|endoftext|> (not in mlx-lm's stop set),
    and then HALLUCINATES a fake 'Human:' turn and answers itself. Cut
    generation at the first special-token marker. Markers decode as a single
    piece, so a per-piece check suffices."""
    m = _SPECIAL_TOKEN.search(piece or "")
    if not m:
        return piece, False
    return piece[:m.start()], True


class MLXLLM(LLMEngine):
    def __init__(self, cfg):
        from mlx_lm import load
        m = cfg.section("llm", "mlx")
        self.max_tokens = m.get("max_tokens", 400)
        self.temperature = m.get("temperature", 0.7)
        self.model, self.tokenizer = load(m.get("model"))
        # Incremental prompt cache: the conversation prefix (persona + tool
        # schemas + history) is KV-evaluated ONCE; each turn only feeds the
        # new tokens. On a 7B/M4 that turns ~7s of per-turn prompt eval into
        # well under a second. Requires append-only messages from the caller
        # (ConversationState guarantees it); any prefix mismatch is detected
        # and falls back to a full re-evaluation, so it can't corrupt output.
        self.cache_enabled = bool(m.get("prompt_cache", True))
        self._cache = None
        self._fed = 0                 # tokens we've fed into the cache
        self._fed_tokens: list = []   # exactly which tokens, for verification

    def reset_cache(self):
        """Call when the message prefix changes (compaction, new session)."""
        self._cache = None
        self._fed = 0
        self._fed_tokens = []

    def prewarm(self, messages: List[Dict[str, str]], tools: list | None = None):
        """Evaluate the session prefix into the cache at boot, so the first
        real turn pays only its own delta (~1-2s) instead of the full prefix
        (~10s on 7B/M4). Generates one throwaway token; trim removes it."""
        if not self.cache_enabled:
            return
        saved = self.max_tokens
        self.max_tokens = 1
        try:
            for _ in self.stream(messages, tools=tools):
                pass
        finally:
            self.max_tokens = saved

    def stream(self, messages: List[Dict[str, str]],
               tools: list | None = None,
               temperature: float | None = None) -> Iterator[str]:
        from mlx_lm import stream_generate
        from mlx_lm.sample_utils import make_sampler  # <-- version-sensitive

        # IMPORTANT: must be iterated from the thread that owns MLX's GPU
        # Stream — in practice, the main thread. Calling from a worker raises
        #   RuntimeError: There is no Stream(gpu, 1) in current thread.
        # `with mx.stream(mx.gpu):` does NOT fix this; the cache is keyed by
        # thread and an empty context manager doesn't populate it. The dialogue
        # layer keeps LLM iteration on main and pushes everything else (synth,
        # play) to workers. Revisit if mlx-lm exposes a thread-init hook.
        #
        # `tools`: Qwen2.5's chat template natively renders OpenAI-style
        # function schemas and the model emits <tool_call>{...}</tool_call>.
        # Passing tools=None keeps the plain-chat path identical to before.
        tokens = self.tokenizer.apply_chat_template(
            messages, add_generation_prompt=True, tokenize=True,
            tools=tools or None,
        )
        # Per-call temperature override: tool-followthrough rounds run near-
        # greedy (protocol compliance), normal chat keeps the personality temp.
        sampler = make_sampler(
            temp=self.temperature if temperature is None else temperature)

        if not self.cache_enabled:
            for resp in stream_generate(
                self.model, self.tokenizer, tokens,
                max_tokens=self.max_tokens, sampler=sampler,  # <-- version-sensitive
            ):
                piece, stop = _cut_at_special(resp.text)
                if piece:
                    yield piece
                if stop:
                    break
            return

        from mlx_lm.models.cache import make_prompt_cache, trim_prompt_cache

        # Integrity: the cache's actual KV offset must equal our bookkeeping.
        # A drifted cache shifts every position and degrades output into
        # protocol junk (<|im_start|> leaking mid-text) — reset, never limp.
        if self._cache is not None:
            offset = getattr(self._cache[0], "offset", None)
            if offset is not None and offset != self._fed:
                print(f"[ llm: cache offset drift ({offset} != {self._fed}) — reset ]")
                self.reset_cache()

        # Verify the cached prefix still matches what we'd render now. An
        # append-only caller keeps this true; any divergence (compaction,
        # changed tools, edited history) resets to a full evaluation.
        if (self._cache is None or self._fed == 0
                or tokens[:self._fed] != self._fed_tokens):
            if self._cache is not None and self._fed > 0:
                print("[ llm: prompt prefix changed — cache reset ]")
            self._cache = make_prompt_cache(self.model)
            self._fed = 0

        new_tokens = tokens[self._fed:]
        if not new_tokens:
            # Degenerate (identical prompt re-sent). Re-feed everything.
            self._cache = make_prompt_cache(self.model)
            self._fed = 0
            new_tokens = tokens

        target = self._fed + len(new_tokens)
        for resp in stream_generate(
            self.model, self.tokenizer, new_tokens,
            max_tokens=self.max_tokens, sampler=sampler,
            prompt_cache=self._cache,
        ):
            piece, stop = _cut_at_special(resp.text)
            if piece:
                yield piece
            if stop:
                break

        # The cache now also holds KV for the freshly *generated* tokens.
        # Trim back to exactly the prompt we fed: next turn re-renders the
        # full conversation (now including this reply as a message) and the
        # suffix after `self._fed` — the templated reply + the next user
        # turn, a few hundred tokens — is all that gets evaluated.
        try:
            current = self._cache[0].offset
            extra = current - target
            if extra > 0:
                trim_prompt_cache(self._cache, extra)
            self._fed = target
            self._fed_tokens = list(tokens)
        except Exception as e:
            # Cache bookkeeping failed — drop it rather than risk corrupt
            # context. Next call falls back to full evaluation.
            print(f"[ llm: cache trim failed ({e}) — resetting ]")
            self.reset_cache()


class AnthropicLLM(LLMEngine):
    """Cloud Thinker (optional): frontier reasoning while EVERYTHING personal
    stays local. Only the current conversation context is sent per request —
    memory.db, files, audio, and tools all remain on-device; tool calls
    execute locally through the same security cage.

    Adapter design: Claude's native tool_use blocks are converted to our
    <tool_call>{json}</tool_call> text protocol on the way out, so the
    dialogue loop, nudges, and parser work unchanged — swapping Thinkers is
    a config line, exactly like every other engine.

    Key: ANTHROPIC_API_KEY env var, else Keychain service 'myra-anthropic'
    (store: security add-generic-password -s myra-anthropic -a myra -w KEY).
    """

    @staticmethod
    def _load_key() -> str:
        import os as _os
        key = _os.environ.get("ANTHROPIC_API_KEY", "")
        if key:
            return key
        try:
            r = subprocess.run(
                ["security", "find-generic-password", "-s",
                 "myra-anthropic", "-w"],
                capture_output=True, text=True, timeout=5)
            if r.returncode == 0:
                return r.stdout.strip()
        except Exception:
            pass
        return ""

    def __init__(self, cfg):
        import anthropic
        m = cfg.section("llm", "anthropic")
        key = self._load_key()
        if not key:
            raise RuntimeError(
                _key_help("myra-anthropic", "ANTHROPIC_API_KEY",
                          "Anthropic")
                + "\nOr switch llm.engine back to mlx.")
        # Placeholder guard: pasting the literal example into Keychain is a
        # silent 401 later — catch it at boot with an actionable message.
        if not key.startswith("sk-ant-"):
            raise RuntimeError(
                "The stored ANTHROPIC key doesn't look real (expected it to "
                f"start with 'sk-ant-', got '{key[:12]}…'). Replace it:\n"
                "  security add-generic-password -U -s myra-anthropic "
                "-a myra -w 'sk-ant-YOUR_REAL_KEY'\n"
                "Get one at console.anthropic.com → API Keys.")
        self.client = anthropic.Anthropic(api_key=key)
        self.model = m.get("model", "claude-sonnet-5")
        # Sonnet 5 / Opus 4.7+ REMOVED temperature/top_p/top_k and the old
        # budget_tokens thinking config — sending any of them is a hard 400.
        # Depth is controlled by adaptive thinking + effort instead. Thinking
        # tokens count against max_tokens, so this ceiling is much higher than
        # the local model's; spoken brevity comes from the persona, not a cap.
        self.max_tokens = int(m.get("max_tokens", 2000))
        self.effort = m.get("effort", "medium")
        self.thinking = bool(m.get("thinking", True))
        self.cache = bool(m.get("prompt_cache", True))
        # Below the model's minimum cacheable prefix nothing caches (silently),
        # so don't pay the write premium on a short prompt.
        self.cache_min_chars = int(m.get("cache_min_chars", 8000))
        self.usage = {"in": 0, "out": 0, "cache_read": 0, "cache_write": 0}
        self.rates = {k: float(v) for k, v in
                      (m.get("price_per_mtok") or {}).items()}
        print(f"[ llm : cloud thinker ({self.model}, effort={self.effort}) "
              "— memory stays local ]")

    def reset_cache(self):
        pass  # server-side; nothing to manage

    # ---- adapters (unit-tested without a key) ----
    @staticmethod
    def convert_messages(messages):
        """Our transcript → (system_str, anthropic_messages). Anthropic takes
        ONE system param; our mid-conversation system notes become inline
        user context blocks. role 'tool' becomes a tagged user message —
        history is plain text; NEW tool use goes through native tool_use."""
        system_parts, out = [], []
        for msg in messages:
            role, content = msg["role"], msg.get("content", "")
            if role == "system":
                if not out:                      # leading system → system param
                    system_parts.append(content)
                else:
                    out.append({"role": "user",
                                "content": f"[context note]\n{content}"})
            elif role == "tool":
                out.append({"role": "user",
                            "content": f"[result of {msg.get('name', 'tool')}]"
                                       f"\n{content}"})
            elif role in ("user", "assistant") and content:
                # Merge consecutive same-role messages (API requires
                # alternation after tool-result folding).
                if out and out[-1]["role"] == role:
                    out[-1]["content"] += "\n" + content
                else:
                    out.append({"role": role, "content": content})
        if not out or out[0]["role"] != "user":
            out.insert(0, {"role": "user", "content": "(conversation begins)"})
        return "\n\n".join(system_parts), out

    @staticmethod
    def convert_tools(tools):
        """OpenAI-style schemas (ours) → Anthropic tool format."""
        out = []
        for t in tools or []:
            f = t.get("function", t)
            out.append({"name": f["name"],
                        "description": f.get("description", ""),
                        "input_schema": f.get("parameters",
                                              {"type": "object",
                                               "properties": {}})})
        return out

    def stream(self, messages, tools=None, temperature=None):
        system, msgs = self.convert_messages(messages)
        # PROMPT CACHING — the difference between a $5 session and a $50 one.
        # Every call re-sends the same ~4.4k tokens of tool schemas + persona,
        # and a single spoken turn makes several calls (tool rounds, guardrail
        # nudges). Caching bills that prefix at ~10% on reads.
        #
        # Caching is a PREFIX match: render order is tools → system → messages,
        # so one breakpoint on the system block covers the tools too. Our
        # transcript is append-only and the volatile per-turn context goes at
        # the END, so the prefix stays byte-identical across calls — that
        # property is what makes this work, don't break it.
        sys_text = system or "You are a helpful voice companion."
        system_blocks = [{"type": "text", "text": sys_text}]
        if self.cache and len(sys_text) > self.cache_min_chars:
            system_blocks[0]["cache_control"] = {"type": "ephemeral"}
        kwargs = dict(model=self.model, max_tokens=self.max_tokens,
                      system=system_blocks,
                      messages=msgs,
                      output_config={"effort": self.effort})
        if self.cache and msgs:
            # Second breakpoint on the last message: within a turn the tool
            # rounds keep appending, so each round reads back everything the
            # previous one just wrote.
            last = msgs[-1]
            if isinstance(last.get("content"), str):
                msgs[-1] = {"role": last["role"], "content": [{
                    "type": "text", "text": last["content"],
                    "cache_control": {"type": "ephemeral"}}]}
        if self.thinking:
            # Adaptive thinking is what makes the model reach for tools and
            # verify itself. We never replay thinking blocks (our transcript
            # is plain text), so there are no block-signature constraints.
            kwargs["thinking"] = {"type": "adaptive"}
        a_tools = self.convert_tools(tools)
        if a_tools:
            kwargs["tools"] = a_tools
        try:
            stream_cm = self.client.messages.stream(**kwargs)
        except Exception as e:                       # surface WHY, not just the type
            msg = str(e)
            low = msg.lower()
            if "credit balance" in low:
                raise RuntimeError(
                    "Anthropic credit balance is empty — add credits at "
                    "console.anthropic.com → Plans & Billing") from e
            if "deprecated" in low or "unexpected" in low:
                raise RuntimeError(
                    f"Cloud rejected a request parameter ({msg}). The model "
                    f"'{self.model}' has a different API surface than the "
                    "config assumes — check llm.anthropic in config.yaml.") from e
            raise
        with stream_cm as stream:
            for event in stream:
                if event.type == "content_block_delta" and \
                        getattr(event.delta, "type", "") == "text_delta":
                    yield event.delta.text
                elif event.type == "content_block_stop":
                    block = getattr(event, "content_block", None)
                    if block is not None and \
                            getattr(block, "type", "") == "tool_use":
                        yield ('<tool_call>'
                               + json.dumps({"name": block.name,
                                             "arguments": block.input})
                               + '</tool_call>')
            self._record(stream.get_final_message().usage)

    def _record(self, u):
        """Accumulate spend and show it. Cost is invisible until the credits
        are gone otherwise — and a voice turn can be several API calls."""
        self.usage["in"] += getattr(u, "input_tokens", 0) or 0
        self.usage["out"] += getattr(u, "output_tokens", 0) or 0
        self.usage["cache_read"] += getattr(u, "cache_read_input_tokens", 0) or 0
        self.usage["cache_write"] += getattr(u, "cache_creation_input_tokens", 0) or 0
        if not self.rates:
            return
        v, r = self.usage, self.rates
        cost = (v["in"] * r.get("input", 0)
                + v["out"] * r.get("output", 0)
                + v["cache_read"] * r.get("cache_read", 0)
                + v["cache_write"] * r.get("cache_write", 0)) / 1_000_000
        served = v["cache_read"] + v["cache_write"] + v["in"]
        hit = (100 * v["cache_read"] / served) if served else 0
        print(f"[ spend: ${cost:.3f} this session · {hit:.0f}% of input served "
              f"from cache ]")


class OpenAICompatLLM(LLMEngine):
    """Any OpenAI-compatible chat endpoint — Kimi, DeepSeek, Together, a local
    vLLM, whatever comes next.

    Why this exists: frontier quality at frontier prices per turn isn't a
    product. Kimi K2.6 is roughly a quarter of Sonnet 5's price with cached
    input an order of magnitude cheaper again, and the wire format is the one
    our tool schemas already speak — so this adapter is thin on purpose.
    Swapping providers is a config change, which is the whole point of the
    registry.

    Raw HTTP rather than an SDK: one fewer dependency, and every provider
    that claims OpenAI compatibility implements exactly this surface.
    """

    def __init__(self, cfg):
        m = cfg.section("llm", "openai_compat")
        self.base_url = (m.get("base_url") or "").rstrip("/")
        self.model = m.get("model")
        self.max_tokens = int(m.get("max_tokens", 1500))
        self.temperature = m.get("temperature", None)
        self.timeout = float(m.get("timeout_s", 90))
        self.extra = dict(m.get("extra_body") or {})
        if not self.base_url or not self.model:
            raise RuntimeError(
                "llm.openai_compat needs base_url and model in config.yaml")
        self.api_key = self._key(m)
        self.usage = {"in": 0, "out": 0, "cache_read": 0}
        self.rates = {k: float(v) for k, v in
                      (m.get("price_per_mtok") or {}).items()}
        print(f"[ llm : {self.model} via {self.base_url} ]")

    @staticmethod
    def _key(m):
        """Keychain first, env second — same rule as the cloud Thinker: a key
        never lives in the repo."""
        import os
        import subprocess
        env = m.get("api_key_env", "OPENAI_API_KEY")
        service = m.get("keychain_service")
        if service:
            try:
                r = subprocess.run(
                    ["security", "find-generic-password", "-s", service,
                     "-w"], capture_output=True, text=True, timeout=10)
                if r.returncode == 0 and r.stdout.strip():
                    return r.stdout.strip()
            except Exception:
                pass
        key = os.environ.get(env, "").strip()
        if not key:
            raise RuntimeError(
                _key_help(service or "myra-llm", env, str(m.get("model"))))
        return key

    def reset_cache(self):
        pass                      # server-side; nothing to manage

    def stream(self, messages, tools=None, temperature=None):
        import json as _json
        import requests
        body = {"model": self.model, "messages": messages,
                "max_tokens": self.max_tokens, "stream": True}
        temp = self.temperature if temperature is None else temperature
        if temp is not None:
            body["temperature"] = temp
        if tools:
            body["tools"] = tools          # our schemas are already this shape
        body.update(self.extra)
        resp = requests.post(
            f"{self.base_url}/chat/completions", json=body, timeout=self.timeout,
            stream=True,
            headers={"Authorization": f"Bearer {self.api_key}",
                     "Content-Type": "application/json"})
        if resp.status_code != 200:
            detail = (resp.text or "")[:300]
            raise RuntimeError(
                f"{self.model} returned {resp.status_code}: {detail}")
        # Tool-call arguments arrive in fragments across deltas and must be
        # reassembled before the JSON is parseable.
        pending = {}
        for raw in resp.iter_lines(decode_unicode=True):
            if not raw or not raw.startswith("data:"):
                continue
            chunk = raw[5:].strip()
            if chunk == "[DONE]":
                break
            try:
                ev = _json.loads(chunk)
            except ValueError:
                continue
            self._record(ev.get("usage"))
            for choice in ev.get("choices") or []:
                delta = choice.get("delta") or {}
                if delta.get("content"):
                    yield delta["content"]
                for tc in delta.get("tool_calls") or []:
                    idx = tc.get("index", 0)
                    slot = pending.setdefault(idx, {"name": "", "args": ""})
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["name"] = fn["name"]
                    if fn.get("arguments"):
                        slot["args"] += fn["arguments"]
        for slot in pending.values():
            if not slot["name"]:
                continue
            try:
                args = _json.loads(slot["args"] or "{}")
            except ValueError:
                args = {}
            yield ('<tool_call>' + json.dumps(
                {"name": slot["name"], "arguments": args}) + '</tool_call>')

    def _record(self, u):
        if not u:
            return
        self.usage["in"] += u.get("prompt_tokens", 0) or 0
        self.usage["out"] += u.get("completion_tokens", 0) or 0
        cached = ((u.get("prompt_tokens_details") or {}).get("cached_tokens")
                  or u.get("cached_tokens") or 0)
        self.usage["cache_read"] += cached
        if not self.rates:
            return
        v, r = self.usage, self.rates
        billed_in = max(0, v["in"] - v["cache_read"])
        cost = (billed_in * r.get("input", 0)
                + v["out"] * r.get("output", 0)
                + v["cache_read"] * r.get("cache_read", 0)) / 1_000_000
        hit = (100 * v["cache_read"] / v["in"]) if v["in"] else 0
        print(f"[ spend: ${cost:.4f} this session · {hit:.0f}% of input "
              "served from cache ]")


# ----------------------------- TTS -----------------------------
# (voice listing helper lives after the TTS classes)
class MacSayTTS(TTSEngine):
    """Zero-dependency day-one voice via macOS `say`. Aborts mid-sentence when
    the user barges in. Upgrade path: Kokoro/Piper (low latency) then
    Chatterbox/Orpheus (expressive 'Her' voice)."""

    def __init__(self, cfg):
        s = cfg.section("tts", "mac_say")
        self.voice = s.get("voice", "Samantha")
        self.rate = s.get("rate", 190)

    # `say` has no separate synth step (the subprocess fork *is* the synth),
    # so synth just normalises text and play_audio does the real work. Means
    # mac_say can't actually pipeline — that's fine, it's the fallback.
    def synth(self, text: str, speed: float = None,
              voice_settings: dict = None):
        text = text.strip()
        return text or None  # `say` has no per-call hooks; affect is a no-op

    def play_audio(self, audio, barge_in: threading.Event) -> None:
        text = audio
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


class KokoroTTS(TTSEngine):
    """Local neural TTS via Kokoro-82M (ONNX runtime). Warm, natural voice —
    the A1.5 swap from macOS `say`. Synthesises one sentence at a time and
    plays through sounddevice; aborts playback the moment barge_in fires.

    The dialogue layer already chunks at sentence boundaries, so synth latency
    is bounded per sentence (typically ~50-250 ms on M4). Upgrade path:
    Chatterbox/Orpheus for expressive emotion-controlled 'Her'-grade voice.
    """

    def __init__(self, cfg, aec=None):
        k = cfg.section("tts", "kokoro")
        self.voice = k.get("voice", "af_heart")
        self.speed = float(k.get("speed", 1.0))
        self.lang = k.get("lang", "en-us")

        # A1.5: pin the output device. Empty string = system default. Substring
        # match (e.g. "AirPods") finds the right CoreAudio device even when
        # macOS hasn't auto-promoted it to the system default.
        self.output_device = resolve_device(k.get("output_device", ""), "output")
        self._device_sr = _device_rate(self.output_device)
        print(f"[ audio out: {describe_device(self.output_device, 'output')} "
              f"@{self._device_sr}Hz ]")

        # A1.5: optional acoustic echo cancellation. When wired, every played
        # sentence is also pushed (resampled to the AEC sample rate) into the
        # canceller's reference queue so the mic can subtract our own voice.
        self.aec = aec

        # Kokoro's G2P letter-spells vowel-less tokens ("Hmm" → "aitch em em",
        # like an acronym). Map disfluencies to speakable spellings just
        # before synth; memory/transcript keep the original text. Overridable
        # in config (tts.kokoro.pronunciations).
        prons = k.get("pronunciations") or {
            "hmm": "hum", "hm": "hum", "mhm": "uh-huh",
            "mmm": "um", "mm": "um",
        }
        self._pron_subs = [
            (re.compile(rf"\b{re.escape(str(word))}\b", re.IGNORECASE), str(say))
            for word, say in prons.items()
        ]

        model_path = expand(k.get(
            "model_path", "~/.ai-companion/models/kokoro-v1.0.onnx"))
        voices_path = expand(k.get(
            "voices_path", "~/.ai-companion/models/voices-v1.0.bin"))

        for path, url in (
            (model_path, _KOKORO_MODEL_URL),
            (voices_path, _KOKORO_VOICES_URL),
        ):
            if not os.path.exists(path):
                raise FileNotFoundError(
                    "Kokoro model file missing:\n  "
                    f"{path}\n"
                    "One-time download:\n"
                    f"  mkdir -p {os.path.dirname(path)}\n"
                    f"  curl -L -o {path} \\\n    {url}\n"
                    "Or flip tts.engine back to mac_say in config.yaml."
                )

        # Import here so the dependency only loads when this engine is selected.
        from kokoro_onnx import Kokoro
        self.kokoro = Kokoro(model_path, voices_path)
        # Pre-warm: the first synth call pays a one-shot ONNX graph cost
        # (~300-800 ms on M4). Burn it now so the user doesn't feel it on the
        # first reply. Throwaway result.
        try:
            self.kokoro.create(".", voice=self.voice, speed=self.speed, lang=self.lang)
        except Exception:
            pass  # warm-up is best-effort; never block startup on it

    def synth(self, text: str, speed: float = None,
              voice_settings: dict = None):
        """Run the model. Returns (samples, sample_rate) or None for empty /
        unspeakable input. `speed` overrides the config pace (A4.5 affect maps
        mood→pace); Kokoro has no expressive controls so voice_settings is
        ignored here. Called from a worker thread by the pipelined dialogue."""
        text = (text or "").strip()
        if not text:
            return None
        # Collapse dotted initialisms so Kokoro doesn't pause-spell them:
        # "U.S." → "US", "U.S.A." → "USA". (Kokoro reads "US" smoothly.)
        text = re.sub(r"\b(?:[A-Za-z]\.){2,}",
                      lambda m: m.group(0).replace(".", ""), text)
        for pat, say in self._pron_subs:
            text = pat.sub(say, text)
        # Kokoro crashes ("need at least one array to concatenate") on chunks
        # that produce zero phonemes — bare numbers, stray punctuation, link
        # debris. If there's nothing alphabetic, there's nothing to say.
        if not re.search(r"[A-Za-z]", text):
            return None
        try:
            samples, sr = self.kokoro.create(
                text, voice=self.voice,
                speed=speed if speed is not None else self.speed,
                lang=self.lang)
        except Exception as e:
            print(f"[ tts: synth failed on {text[:40]!r}: {e} ]")
            return None
        if samples is None or len(samples) == 0:
            return None
        samples, sr = _match_device_rate(samples, sr, self._device_sr)
        n = min(int(sr * 0.008), len(samples) // 4)
        if n > 0:                       # 8 ms edge fades kill boundary clicks
            ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)
            samples = samples.copy()
            samples[:n] *= ramp
            samples[-n:] *= ramp[::-1]
        return (samples, sr)

    def play_audio(self, audio, barge_in: threading.Event) -> None:
        samples, sr = audio
        # Feed AEC reference *before* playback starts. The reference queue is
        # then drained one frame per captured mic frame; speex's adaptive
        # filter handles the speaker→air→mic delay (~50-250 ms) as long as
        # filter_length is set big enough. See config audio.aec.filter_length_ms.
        if self.aec is not None:
            ref = self._resample_for_aec(samples, int(sr))
            self.aec.feed_reference(ref)
        sd.play(samples, sr, device=self.output_device, latency="high")
        # Poll for barge-in. Using duration as the loop bound avoids depending
        # on sd.get_stream() which behaves differently across versions.
        duration = len(samples) / float(sr)
        start = time.time()
        while time.time() - start < duration:
            if barge_in.is_set():
                sd.stop()
                # Drop any reference samples we'd queued for the now-cancelled
                # tail of this sentence — otherwise the mic callback would
                # try to "cancel" them from the user's voice that's actually
                # being captured next.
                if self.aec is not None:
                    self.aec.reset()
                return
            time.sleep(0.03)
        sd.wait()  # ensure the tail flushes cleanly

    def _resample_for_aec(self, samples: np.ndarray, src_sr: int) -> np.ndarray:
        """Kokoro emits 24 kHz; AEC works at the mic rate (16 kHz). One-shot
        polyphase resample — quality is fine for AEC reference (the filter
        just needs the spectral content, not pristine playback fidelity)."""
        target_sr = self.aec.sample_rate
        if src_sr == target_sr:
            return samples.astype(np.float32, copy=False)
        from scipy.signal import resample_poly
        from math import gcd
        g = gcd(int(src_sr), int(target_sr))
        up = target_sr // g
        down = src_sr // g
        return resample_poly(samples, up, down).astype(np.float32)


class ElevenLabsTTS(TTSEngine):
    """Optional cloud Talker (beta): expressive, context-aware prosody that
    no open local model can deliver in real time on M-series today (measured:
    CSM-1B RTF 4.2, Chatterbox 2.4-3 — see experiments/csm/README.md).

    PRIVACY (blueprint §8.8, honest disclosure): ONLY the reply text MYRA is
    about to speak is sent to ElevenLabs for synthesis. Conversation history,
    memory, and the user's voice never leave the device. Enabled only when
    ELEVENLABS_API_KEY is set AND tts.engine: elevenlabs — off by default.
    """

    @staticmethod
    def _load_key() -> str:
        """Key lookup: env var, then macOS Keychain (service
        'myra-elevenlabs'). Keychain is the recommended home — secrets never
        live in config/prompts (blueprint §8.7), and it works when the Swift
        app spawns the core (which doesn't inherit your shell exports).
        Store once with:
          security add-generic-password -s myra-elevenlabs -a myra -w '<KEY>'
        """
        import os as _os
        key = _os.environ.get("ELEVENLABS_API_KEY", "")
        if key:
            return key
        try:
            r = subprocess.run(
                ["security", "find-generic-password", "-s",
                 "myra-elevenlabs", "-w"],
                capture_output=True, text=True, timeout=5)
            if r.returncode == 0:
                return r.stdout.strip()
        except Exception:
            pass
        return ""

    def __init__(self, cfg, aec=None):
        e = cfg.section("tts", "elevenlabs")
        self.api_key = self._load_key()
        if not self.api_key:
            raise RuntimeError(
                _key_help("myra-elevenlabs", "ELEVENLABS_API_KEY",
                          "ElevenLabs")
                + "\nOr switch tts.engine back to kokoro.")
        self.voice_id = e.get("voice_id", "EXAVITQu4vr4xnSDxMaL")  # 'Sarah'
        self.model_id = e.get("model", "eleven_flash_v2_5")        # low latency
        self.output_device = resolve_device(e.get("output_device", ""), "output")
        self._device_sr = _device_rate(self.output_device)
        print(f"[ audio out: {describe_device(self.output_device, 'output')} "
              f"@{self._device_sr}Hz (elevenlabs voice={self.voice_id[:8]}…) ]")
        self.aec = aec

    def synth(self, text: str, speed: float = None,
              voice_settings: dict = None):
        import requests
        text = (text or "").strip()
        if not text:
            return None
        # A4.5: mood drives the voice CHARACTER (stability/style), not just
        # pace — this is what makes the emotion audible.
        body = {"text": text, "model_id": self.model_id,
                "output_format": "pcm_24000"}
        if voice_settings:
            body["voice_settings"] = voice_settings
        try:
            r = requests.post(
                f"https://api.elevenlabs.io/v1/text-to-speech/{self.voice_id}",
                headers={"xi-api-key": self.api_key},
                json=body,
                params={"output_format": "pcm_24000"},
                timeout=20)
            r.raise_for_status()
            samples = np.frombuffer(r.content, dtype=np.int16).astype(np.float32) / 32768.0
            if not len(samples):
                return None
            samples, out_sr = _match_device_rate(samples, 24000,
                                                 self._device_sr)
            # 8ms edge fades: per-sentence clips through repeated sd.play
            # calls click/crackle at the boundaries on built-in speakers.
            n = min(int(out_sr * 0.008), len(samples) // 4)
            if n > 0:
                ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)
                samples = samples.copy()
                samples[:n] *= ramp
                samples[-n:] *= ramp[::-1]
            return (samples, out_sr)
        except Exception as e:
            print(f"[ tts: elevenlabs failed ({e}) ]")
            return None

    # Reuse Kokoro's playback path behaviourally: play + barge-in + AEC ref.
    def play_audio(self, audio, barge_in: threading.Event) -> None:
        samples, sr = audio
        if self.aec is not None:
            try:
                from scipy.signal import resample_poly
                from math import gcd
                g = gcd(sr, self.aec.sample_rate)
                ref = resample_poly(samples, self.aec.sample_rate // g, sr // g)
                self.aec.feed_reference(ref.astype(np.float32))
            except Exception:
                pass
        # latency='high': bigger CoreAudio buffer — stops underrun crackle
        # on built-in speakers at the cost of ~20ms start delay.
        sd.play(samples, sr, device=self.output_device, latency="high")
        duration = len(samples) / float(sr)
        start = time.time()
        while time.time() - start < duration:
            if barge_in.is_set():
                sd.stop()
                if self.aec is not None:
                    self.aec.reset()
                return
            time.sleep(0.03)
        sd.wait()


# ----------------------------- Memory -----------------------------
class FishAudioTTS(ElevenLabsTTS):
    """Fish Audio (S2) — same voice quality tier as ElevenLabs at a fraction
    of the price, and, unlike ElevenLabs, the underlying models (Fish Speech /
    OpenAudio) are open weights.

    That second point is the strategic one for MYRA: the voice is where the
    product's identity lives, and an open model means the voice can eventually
    run ON the machine with no API in the path at all. Renting a voice forever
    is the dependency we most need to escape; renting reasoning is far less
    damaging.

    Subclasses ElevenLabsTTS deliberately — playback, AEC reference feeding,
    barge-in, resampling and edge fades are all identical and already tuned.
    Only the HTTP call differs.
    """

    @staticmethod
    def _load_key(service="myra-fish", env="FISH_API_KEY") -> str:
        import os
        import subprocess
        key = os.environ.get(env, "").strip()
        if key:
            return key
        try:
            r = subprocess.run(["security", "find-generic-password",
                                "-s", service, "-w"],
                               capture_output=True, text=True, timeout=10)
            if r.returncode == 0:
                return r.stdout.strip()
        except Exception:
            pass
        return ""

    def __init__(self, cfg, aec=None):
        f = cfg.section("tts", "fish")
        self.api_key = self._load_key(
            f.get("keychain_service", "myra-fish"),
            f.get("api_key_env", "FISH_API_KEY"))
        if not self.api_key:
            raise RuntimeError(
                _key_help(f.get("keychain_service", "myra-fish"),
                          f.get("api_key_env", "FISH_API_KEY"),
                          "Fish Audio (get one at fish.audio)")
                + "\nOr switch tts.engine back to kokoro.")
        self.base_url = (f.get("base_url") or "https://api.fish.audio").rstrip("/")
        self.model_id = f.get("model", "s2")
        # A cloned/library voice id. Empty uses the account default.
        self.voice_id = f.get("voice_id", "") or ""
        if not self.voice_id:
            # Without a reference_id Fish picks a voice per REQUEST, and we
            # synthesise per sentence — so her voice changes mid-reply. This
            # is never what anyone wants; it just isn't an error to Fish.
            print("[ tts: fish has no voice_id set — her voice will CHANGE "
                  "between sentences. Pick one with "
                  "'python run.py --audition' and set tts.fish.voice_id ]")
        self.output_device = resolve_device(f.get("output_device", ""), "output")
        self._device_sr = _device_rate(self.output_device)
        print(f"[ audio out: {describe_device(self.output_device, 'output')} "
              f"@{self._device_sr}Hz (fish model={self.model_id}"
              + (f" voice={self.voice_id[:8]}…" if self.voice_id else "")
              + ") ]")
        self.aec = aec

    def synth(self, text: str, speed: float = None,
              voice_settings: dict = None):
        import requests
        text = (text or "").strip()
        if not text:
            return None
        # Ask for raw PCM at the same rate the ElevenLabs path uses, so the
        # inherited resample/fade/playback code is unchanged.
        body = {"text": text, "format": "pcm", "sample_rate": 24000,
                "latency": "balanced"}
        if self.voice_id:
            body["reference_id"] = self.voice_id
        # Mood mapping: our affect layer speaks ElevenLabs' vocabulary
        # (stability/style). Fish exposes pace/volume, so translate rather
        # than dropping the emotion on the floor.
        if voice_settings:
            style = float(voice_settings.get("style", 0.0) or 0.0)
            body["prosody"] = {"speed": round(1.0 + 0.15 * style, 3)}
        if speed:
            body.setdefault("prosody", {})["speed"] = round(float(speed), 3)
        try:
            r = requests.post(
                f"{self.base_url}/v1/tts",
                headers={"Authorization": f"Bearer {self.api_key}",
                         "model": self.model_id},
                json=body, timeout=25)
            r.raise_for_status()
            samples = np.frombuffer(r.content, dtype=np.int16) \
                .astype(np.float32) / 32768.0
            if not len(samples):
                return None
            samples, out_sr = _match_device_rate(samples, 24000,
                                                 self._device_sr)
            n = min(int(out_sr * 0.008), len(samples) // 4)
            if n > 0:
                ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)
                samples = samples.copy()
                samples[:n] *= ramp
                samples[-n:] *= ramp[::-1]
            return (samples, out_sr)
        except Exception as e:
            print(f"[ tts: fish failed ({e}) ]")
            return None


class SimpleMemory(Memory):
    """Plaintext JSON conversation log. Stage A2 replaces this with an
    encrypted store + vector recall (see blueprint §8.3 and §8.7)."""

    def __init__(self, cfg):
        # A2 nested under memory.simple.path; old top-level memory.path kept
        # as a fallback so any user-customised configs don't break silently.
        self.path = expand(
            cfg.get("memory", "simple", "path", default=None)
            or cfg.get("memory", "path",
                       default="~/.ai-companion/memory.json")
        )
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


def _keychain_lookalikes(expected: str):
    """Service names in the Keychain that resemble `expected`.

    A mistyped `security add-generic-password -s` (a stray leading hyphen, an
    underscore, a plural) stores the key under a name nothing will ever look
    up, and the only symptom is "no API key found" — which sends you hunting
    for a problem in the wrong place. So when a lookup fails, say what IS
    there. Only service names are read; secrets are never touched.
    """
    import re
    import subprocess
    try:
        r = subprocess.run(["security", "dump-keychain"],
                           capture_output=True, text=True, timeout=15)
    except Exception:
        return []
    if r.returncode != 0:
        return []
    core = re.sub(r"[^a-z0-9]", "", (expected or "").lower())
    found = set()
    for name in re.findall(r'"svce"<blob>="([^"]*)"', r.stdout or ""):
        squashed = re.sub(r"[^a-z0-9]", "", name.lower())
        if core and (core in squashed or squashed in core) and name != expected:
            found.add(name)
    return sorted(found)


def _key_help(expected_service: str, env: str, what: str) -> str:
    """A key-not-found message that actually helps."""
    msg = [f"No API key found for {what}.",
           f"  security add-generic-password -s {expected_service} -a myra "
           f"-w '<YOUR_KEY>'",
           f"or export {env}."]
    near = _keychain_lookalikes(expected_service)
    if near:
        msg.insert(1, "")
        msg.insert(2, "The Keychain DOES hold a similar entry, so the key is "
                      "probably stored under a mistyped name:")
        for n in near:
            msg.insert(3, f"    found: {n!r}   expected: "
                          f"{expected_service!r}")
        msg.insert(3 + len(near), "Delete the bad one and re-add it:")
        msg.insert(4 + len(near),
                   f"    security delete-generic-password -s {near[0]!r} "
                   "-a myra")
    return "\n".join(msg)


def audition_voices(cfg, text: str = None) -> int:
    """Speak the same line in each available voice so you can choose by ear.

    Picking a voice from a list of names is guesswork — and the voice IS the
    product's face, so it deserves a real comparison rather than a shrug.
    """
    import requests
    engine = cfg.get("tts", "engine")
    line = text or ("Hey, it's Myra. This is how I'd sound if you picked me. "
                    "Want me to put some music on?")
    if engine != "fish":
        print(f"Audition currently supports the fish engine; tts.engine is "
              f"{engine!r}.")
        return 1
    f = cfg.section("tts", "fish")
    key = FishAudioTTS._load_key(f.get("keychain_service", "myra-fish"),
                                 f.get("api_key_env", "FISH_API_KEY"))
    if not key:
        print(_key_help(f.get("keychain_service", "myra-fish"),
                        f.get("api_key_env", "FISH_API_KEY"), "Fish Audio"))
        return 1
    base = (f.get("base_url") or "https://api.fish.audio").rstrip("/")
    try:
        r = requests.get(f"{base}/model", params={"page_size": 30},
                         headers={"Authorization": f"Bearer {key}"}, timeout=20)
        r.raise_for_status()
        items = r.json()
        items = items.get("items", items) if isinstance(items, dict) else items
    except Exception as e:
        print(f"Couldn't list voices: {e}")
        return 1

    import threading
    tts = FishAudioTTS(cfg)
    print(f"\nAuditioning {len(items or [])} voices. Ctrl-C to stop.\n")
    for v in items or []:
        vid = v.get("_id") or v.get("id") or ""
        name = v.get("title") or v.get("name", "")
        if not vid:
            continue
        print(f"  {vid}  {name}", flush=True)
        tts.voice_id = vid                  # override per audition
        try:
            audio = tts.synth(line)
            if audio is None:
                print("      (failed to synthesise)")
                continue
            tts.play_audio(audio, threading.Event())
        except KeyboardInterrupt:
            print("\nstopped")
            break
        except Exception as e:
            print(f"      (error: {e})")
    print("\nPut the id you liked in tts.fish.voice_id, then restart.\n")
    return 0


def list_voices(cfg) -> int:
    """Print the configured voice and what else is available.

    "Which voice is she using and how do I change it?" should not require
    reading source or curling an API by hand.
    """
    import requests
    engine = cfg.get("tts", "engine")
    print(f"\nTTS engine: {engine}")

    if engine == "elevenlabs":
        e = cfg.section("tts", "elevenlabs")
        current = e.get("voice_id", "")
        key = ElevenLabsTTS._load_key()
        print(f"current tts.elevenlabs.voice_id: {current or '(default)'}\n")
        if not key:
            print("No API key found — can't list voices.")
            return 1
        try:
            r = requests.get("https://api.elevenlabs.io/v1/voices",
                             headers={"xi-api-key": key}, timeout=20)
            r.raise_for_status()
            for v in r.json().get("voices", []):
                mark = "*" if v.get("voice_id") == current else " "
                labels = v.get("labels") or {}
                desc = ", ".join(f"{k}={v2}" for k, v2 in labels.items()
                                 if k in ("gender", "accent", "age",
                                          "description"))
                print(f" {mark} {v.get('voice_id','')}  {v.get('name','')}"
                      + (f"   [{desc}]" if desc else ""))
        except Exception as ex:
            print(f"Couldn't list voices: {ex}")
            return 1

    elif engine == "fish":
        f = cfg.section("tts", "fish")
        current = f.get("voice_id", "")
        key = FishAudioTTS._load_key(f.get("keychain_service", "myra-fish"),
                                     f.get("api_key_env", "FISH_API_KEY"))
        print(f"current tts.fish.voice_id: {current or '(account default)'}\n")
        if not key:
            print("No API key found — can't list voices.")
            return 1
        base = (f.get("base_url") or "https://api.fish.audio").rstrip("/")
        try:
            r = requests.get(f"{base}/model", params={"page_size": 30},
                             headers={"Authorization": f"Bearer {key}"},
                             timeout=20)
            r.raise_for_status()
            items = r.json()
            items = items.get("items", items) if isinstance(items, dict) else items
            for v in items or []:
                vid = v.get("_id") or v.get("id") or ""
                mark = "*" if vid == current else " "
                print(f" {mark} {vid}  {v.get('title') or v.get('name','')}")
            print("\nTo clone your own: create it at fish.audio, then put its "
                  "id in tts.fish.voice_id.")
        except Exception as ex:
            print(f"Couldn't list voices: {ex}")
            return 1
    else:
        print("This engine has no remote voice list.")
        if engine == "kokoro":
            print("Set tts.kokoro.voice — af_heart, af_bella, af_nicole, "
                  "bf_emma (UK), and more:")
            print("  https://huggingface.co/hexgrad/Kokoro-82M/blob/main/VOICES.md")
        elif engine == "mac_say":
            print("Set tts.mac_say.voice — run `say -v ?` to list them.")
    print("\nChange it in config.yaml, then restart. `*` marks the one in use.\n")
    return 0
