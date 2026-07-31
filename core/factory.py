"""Builds the running system from config. Engines are looked up by name in
registries, so adding/swapping an implementation is a one-line registry entry
plus a config change — never edits to the dialogue logic."""
import inspect

from .config import Config
from .audio import Microphone, EchoCanceller
from .personality import load_persona
from .engines import (FishAudioTTS, OpenAICompatLLM, 
    FasterWhisperSTT, ParakeetMLXSTT, WhisperMLXSTT,
    MLXLLM, AnthropicLLM, MacSayTTS, KokoroTTS, ElevenLabsTTS, SimpleMemory,
)
from .memory import SQLiteMemory
from .dialogue import StreamingPipelineEngine, TextPipelineEngine, FullDuplexEngine

STT_REGISTRY = {"faster_whisper": FasterWhisperSTT, "parakeet_mlx": ParakeetMLXSTT,
                "whisper_mlx": WhisperMLXSTT}
LLM_REGISTRY = {"mlx": MLXLLM, "anthropic": AnthropicLLM,
                "openai_compat": OpenAICompatLLM}


TTS_REGISTRY = {"mac_say": MacSayTTS, "kokoro": KokoroTTS,
                "elevenlabs": ElevenLabsTTS,
                "fish": FishAudioTTS}
MEMORY_REGISTRY = {"simple": SimpleMemory, "sqlite": SQLiteMemory}
DIALOGUE_REGISTRY = {
    "streaming_pipeline": StreamingPipelineEngine,
    "text_pipeline": TextPipelineEngine,
    "full_duplex": FullDuplexEngine,
}


class RouterLLM:
    """Local-first hybrid, per the blueprint: chat runs on the local model,
    the cloud Thinker handles anything that has to be RIGHT.

    A companion's turns are mostly social ("how's it going", "yeah", "nice").
    Paying frontier prices for those drains the balance without buying any of
    the quality the cloud is for. The rule below is deliberately biased toward
    the cloud: a turn goes local only when it is clearly small talk with
    nothing to get wrong. A question, an action, a time reference, or a tool
    result already in flight all escalate.
    """

    def __init__(self, cloud, local_factory, cfg):
        r = cfg.section("llm", "router")
        self._cloud, self._local_factory, self._local = cloud, local_factory, None
        self.max_local_chars = int(r.get("max_local_chars", 80))
        self._explain = bool(r.get("explain", True))
        # Extra escalation patterns live in config, not in this file — new
        # capabilities shouldn't need an engine edit to stop being misrouted.
        import re as _re
        self._extra = [_re.compile(p, _re.IGNORECASE)
                       for p in (r.get("escalate_patterns") or [])]

    def _local_engine(self):
        if self._local is None:
            self._local = self._local_factory()
        return self._local

    @staticmethod
    def _last_user(messages):
        for m in reversed(messages or []):
            if m.get("role") == "user":
                return m.get("content") or ""
        return ""

    def needs_cloud(self, messages, tools=None) -> bool:
        from .dialogue import (_STOCK_QUERY, _TEMPORAL_QUERY,
                               _USER_ACTION_REQUEST)
        # A tool already ran this turn — we're past small talk.
        if any(m.get("role") == "tool" for m in messages or []):
            return True
        text = self._last_user(messages).strip()
        if not text or len(text) > self.max_local_chars or "?" in text:
            return True
        pats = (_USER_ACTION_REQUEST, _TEMPORAL_QUERY, _STOCK_QUERY)
        return any(p.search(text) for p in pats) \
            or any(p.search(text) for p in self._extra)

    def stream(self, messages, tools=None, temperature=None):
        if self.needs_cloud(messages, tools):
            yield from self._cloud.stream(messages, tools=tools,
                                          temperature=temperature)
            return
        if self._explain:
            print("[ router: small talk → local model (no cloud spend) ]")
        yield from self._local_engine().stream(messages, tools=tools,
                                               temperature=temperature)

    def reset_cache(self):
        for e in (self._cloud, self._local):
            if e is not None and hasattr(e, "reset_cache"):
                e.reset_cache()


class FallbackLLM:
    """Cloud Thinker with a local safety net. If the cloud call fails mid-
    conversation (no credits, rate limit, offline), MYRA finishes the turn on
    the local model instead of crashing — and says nothing about it. The
    local engine is loaded lazily so the happy path costs nothing."""

    def __init__(self, primary, build_backup, cooldown_s: float = 300.0):
        self._primary = primary
        self._build_backup = build_backup
        self._backup = None
        self._warned = False
        # Circuit breaker: after a failure, stop attempting the cloud for
        # cooldown_s. Without this every turn paid a doomed HTTP round-trip
        # before falling back — the single biggest latency regression when
        # an account has no credits.
        self._cooldown_s = cooldown_s
        self._dead_until = 0.0

    def _fallback(self):
        if self._backup is None:
            print("[ llm : cloud unavailable — loading local fallback… ]")
            self._backup = self._build_backup()
        return self._backup

    def reset_cache(self):
        for e in (self._primary, self._backup):
            if e is not None and hasattr(e, "reset_cache"):
                e.reset_cache()

    def stream(self, messages, tools=None, temperature=None):
        import time as _t
        if _t.time() < self._dead_until:          # breaker open — skip cloud
            yield from self._fallback().stream(messages, tools=tools,
                                               temperature=temperature)
            return
        try:
            # Buffer the first chunk so a connection-time failure can still
            # be rerouted to the local model before anything is spoken.
            it = self._primary.stream(messages, tools=tools,
                                      temperature=temperature)
            first = next(it, None)
        except Exception as e:
            self._dead_until = _t.time() + self._cooldown_s
            if not self._warned:
                # Print WHY, not just the exception class. "BadRequestError"
                # told us nothing while an empty credit balance silently
                # demoted every turn to the local model for a whole session.
                why = str(e).strip() or type(e).__name__
                low = why.lower()
                if "credit balance" in low or "billing" in low:
                    why = ("Anthropic credits are exhausted — top up at "
                           "console.anthropic.com → Plans & Billing")
                elif len(why) > 200:
                    why = why[:200] + "…"
                print(f"[ llm : CLOUD OFF — {why} ]")
                print(f"[ llm : falling back to the local model for "
                      f"{int(self._cooldown_s / 60)} min; answers will be "
                      "noticeably weaker ]")
                self._warned = True
            yield from self._fallback().stream(messages, tools=tools,
                                               temperature=temperature)
            return
        if first is not None:
            yield first
            yield from it


def _pick(registry, name, kind):
    if name not in registry:
        raise ValueError(
            f"Unknown {kind} engine '{name}'. Options: {list(registry)}"
        )
    return registry[name]


def _build_aec(cfg: Config):
    """Build the shared EchoCanceller, or None if disabled / unavailable.
    AEC is what lets the system work without headphones — without it, the AI's
    own voice through laptop speakers loops back into the mic."""
    aec_cfg = cfg.section("audio", "aec")
    if not aec_cfg.get("enabled", True):
        print("[ aec : disabled in config ]")
        return None
    sr = cfg.get("audio", "sample_rate", default=16000)
    frame_ms = cfg.get("audio", "frame_ms", default=30)
    frame_size = int(sr * frame_ms / 1000)
    # Filter length = max echo delay AEC can model. Laptop speaker → mic
    # roundtrip is ~50-150 ms; Bluetooth/AirPods can hit 200-300 ms. We
    # default generously (256 ms) so the adaptive filter doesn't run out of
    # working window.
    filter_length_ms = aec_cfg.get("filter_length_ms", 256)
    filter_length = int(sr * filter_length_ms / 1000)
    try:
        aec = EchoCanceller(frame_size, filter_length, sr)
        print(f"[ aec : speex, frame={frame_ms}ms, filter={filter_length_ms}ms ]")
        return aec
    except ImportError:
        print("[ aec : speexdsp not installed — running without it. "
              "`brew install speexdsp && pip install speexdsp` to enable. ]")
        return None


class FallbackTTS:
    """Speak through the first engine that works, and stop trying the ones
    that don't.

    A voice companion whose TTS provider is out of credit doesn't degrade —
    it goes mute, which is total failure. So the configured engine is tried
    first and, on a hard failure, we fall through a chain (a paid cloud voice,
    then a local neural one, then the OS voice, which cannot fail).

    Two rules that make this behave:
      • Engines are built LAZILY. Constructing ElevenLabs without a key
        raises, and that must not stop MYRA booting when Fish is the choice.
      • Whichever engine produced the audio must also play it — sample rates,
        AEC reference feeding and barge-in differ per engine.
    """

    def __init__(self, cfg, aec, primary_name, chain_names):
        self._cfg, self._aec = cfg, aec
        self._names = [primary_name] + [n for n in chain_names
                                        if n != primary_name]
        self._built = {}
        self._dead = set()
        self._active = None            # engine that produced the last audio
        self._announced = False

    def _engine(self, name):
        if name in self._dead:
            return None
        if name not in self._built:
            try:
                cls = _pick(TTS_REGISTRY, name, "TTS")
                self._built[name] = cls(self._cfg, self._aec) \
                    if _takes_aec(cls) else cls(self._cfg)
            except Exception as e:
                print(f"[ tts: {name} unavailable ({str(e).splitlines()[0]}) ]")
                self._dead.add(name)
                self._built[name] = None
        return self._built.get(name)

    def synth(self, text, speed=None, voice_settings=None):
        for name in self._names:
            eng = self._engine(name)
            if eng is None:
                continue
            try:
                audio = eng.synth(text, speed=speed,
                                  voice_settings=voice_settings)
            except Exception as e:
                print(f"[ tts: {name} failed ({e}) ]")
                audio = None
            if audio is not None:
                if name != self._names[0] and not self._announced:
                    print(f"[ tts: falling back to {name} — "
                          f"{self._names[0]} isn't answering ]")
                    self._announced = True
                self._active = eng
                return audio
            # A None from the primary is a real failure (key/credit/network),
            # not silence: retire it for this run rather than paying the
            # timeout on every sentence.
            if name == self._names[0]:
                self._dead.add(name)
        print("[ tts: every engine failed — she has no voice this turn ]")
        return None

    def play_audio(self, audio, barge_in):
        eng = self._active
        if eng is not None:
            eng.play_audio(audio, barge_in)

    def speak(self, text, barge_in=None, **kw):
        """Synth + play in one call, with the same failover as synth().

        Every real engine has this; the wrapper didn't, so the silence
        check-in crashed her with AttributeError. A wrapper that implements
        only the methods you happened to think of is a landmine — the caller
        has no way to know which parts of the interface survive wrapping.
        """
        import threading as _t
        audio = self.synth(text, **kw)
        if audio is None:
            return
        self.play_audio(audio, barge_in if barge_in is not None else _t.Event())


def _takes_aec(cls) -> bool:
    import inspect
    try:
        return "aec" in inspect.signature(cls).parameters
    except (TypeError, ValueError):
        return False


def _build_tts(cfg: Config, aec):
    """Build TTS, passing aec only to engines whose constructor accepts it.
    Keeps engines that can't feed reference (e.g. MacSayTTS) signature-clean."""
    primary = cfg.get("tts", "engine")
    chain = cfg.get("tts", "fallback", default=None) or []
    if chain:
        # Don't construct the primary here — FallbackTTS builds lazily so a
        # missing key on ANY engine can't stop MYRA booting.
        print(f"[ tts: {primary} (fallback: {', '.join(chain)}) ]")
        return FallbackTTS(cfg, aec, primary, list(chain))
    tts_cls = _pick(TTS_REGISTRY, primary, "TTS")
    if "aec" in inspect.signature(tts_cls).parameters:
        return tts_cls(cfg, aec=aec)
    return tts_cls(cfg)


def _build_agent(cfg: Config, sink=None, memory=None):
    """A3: the gated tool layer. Cage first — SecurityPolicy + AuditLog wrap
    every tool; the registry is the capability allowlist (config opt-in)."""
    a = cfg.section("agent")
    if not a.get("enabled", True):
        print("[ agent: disabled in config ]")
        return None
    from .config import expand
    from .security import SecurityPolicy
    from .audit import AuditLog
    from .tools import build_registry
    from .agent import AgentLoop
    import os
    workspace = expand(a.get("workspace", "~/.ai-companion/workspace"))
    os.makedirs(workspace, exist_ok=True)
    policy = SecurityPolicy(workspace=workspace)
    audit = AuditLog(a.get("audit_log", "~/.ai-companion/audit.log"))
    ok, msg = audit.verify()
    if not ok:
        print(f"[ agent: ⚠ AUDIT LOG TAMPER CHECK FAILED — {msg} ]")
    registry = build_registry(cfg, resolve=policy.resolve)
    # macOS native tools (Notes/Reminders/Calendar/open/shell). No-op off-Mac.
    # sink lets screen tools (A7 point_screen) draw via the UI bridge.
    from .macos_tools import register_macos_tools
    mac_added = register_macos_tools(registry, cfg, policy.resolve, policy,
                                     sink=sink)
    if mac_added:
        print(f"[ agent: macos tools={mac_added} ]")
    # MCP servers from config: third-party tools, same cage. Default CONFIRM.
    servers = a.get("mcp_servers") or {}
    if servers:
        from .mcp_client import MCPProvider
        provider = MCPProvider(servers,
                               call_timeout_s=float(a.get("mcp_timeout_s", 30)))
        try:
            added = provider.start(registry)
            if added:
                print(f"[ agent: mcp tools={added} ]")
        except Exception as e:
            print(f"[ agent: mcp startup failed: {e} — native tools only ]")
    # Persona tools: she can change her own style on request and record how
    # this user likes to be talked to. Needs memory (that's where the dynamic
    # layers live), so it's skipped for memory-less builds.
    if memory is not None:
        from .tools import make_persona_tools
        for tool in make_persona_tools(memory, cfg):
            registry.register(tool)
    agent = AgentLoop(registry, policy, audit,
                      max_rounds=int(a.get("max_tool_rounds", 4)))
    # Background jobs (digital-worker runtime): own agent loop per task,
    # SAME cage, confirm-gated actions fail closed in the background.
    j = a.get("jobs", {}) or {}
    if j.get("enabled", True):
        from .jobs import JobManager
        agent.jobs = JobManager(agent, workspace,
                                max_rounds=int(j.get("max_rounds", 12)),
                                max_active=int(j.get("max_active", 3)))
        from .tools import make_job_tools
        for tool in make_job_tools(agent.jobs):
            registry.register(tool)
    else:
        agent.jobs = None
    print(f"[ agent: tools={registry.names()} workspace={workspace} ]")
    return agent


def _build_llm(cfg: Config):
    """Build the Thinker. When the cloud engine is selected, wrap it so a
    failure (no credits, offline, rate limit) silently degrades to the local
    model instead of ending the conversation."""
    name = cfg.get("llm", "engine")
    engine = _pick(LLM_REGISTRY, name, "LLM")(cfg)
    if name == "mlx" or not cfg.get("llm", "fallback_to_local", default=True):
        return engine
    wrapped = FallbackLLM(engine, lambda: MLXLLM(cfg))
    if cfg.get("llm", "router", "enabled", default=False):
        print("[ llm : router on — small talk local, everything else cloud ]")
        return RouterLLM(wrapped, lambda: MLXLLM(cfg), cfg)
    return wrapped


def _attach_wake(engine, cfg):
    """Arm the wake gate if configured. Off by default — an un-enrolled gate
    that rejects everything is worse than no gate."""
    from .wake import WakeGate
    # The engine needs its config to build the fast wake STT lazily.
    engine._cfg = cfg
    gate = WakeGate(cfg)
    if gate.enabled:
        engine.wake = gate
        who = ("phrase + voice" if gate.verify_speaker
               and gate.profile.enrolled() else "phrase only")
        print(f"[ wake: asleep until {gate.phrase!r} ({who}); "
              f"{gate.session_s:.0f}s sessions ]")
    return engine


def _attach_commands(engine, cfg):
    """Give the engine its zero-token command router (no-op without an agent)."""
    agent = getattr(engine, "agent", None)
    if agent is None:
        return engine
    from .commands import CommandRouter
    router = CommandRouter(agent, cfg)
    if len(router):
        engine.commands = router
        print(f"[ commands: {len(router)} deterministic intents "
              "(these turns cost no tokens) ]")
    return engine


def build_dialogue(cfg: Config):
    engine_name = cfg.get("dialogue", "engine")

    # Text mode: same brain (LLM + memory + agent), no audio stack at all —
    # no mic, no TTS, no STT, no AEC. Boots in seconds, scriptable.
    if engine_name == "text_pipeline":
        llm = _build_llm(cfg)
        memory = _pick(MEMORY_REGISTRY, cfg.get("memory", "engine"), "memory")(cfg)
        return _attach_commands(
            TextPipelineEngine(llm, memory, load_persona(cfg, memory),
                               agent=_build_agent(cfg, memory=memory)), cfg)

    aec = _build_aec(cfg)
    stt = _pick(STT_REGISTRY, cfg.get("stt", "engine"), "STT")(cfg)
    llm = _build_llm(cfg)
    tts = _build_tts(cfg, aec)
    memory = _pick(MEMORY_REGISTRY, cfg.get("memory", "engine"), "memory")(cfg)
    persona = load_persona(cfg, memory)
    mic = Microphone(cfg, aec=aec)
    sr = cfg.get("audio", "sample_rate", default=16000)

    # Sink BEFORE agent: A7 screen tools draw through the UI bridge.
    from .bridge import build_sink
    sink = build_sink(cfg)
    if hasattr(sink, "start"):
        sink.start()
    agent = _build_agent(cfg, sink=sink, memory=memory)

    dialogue_cls = _pick(DIALOGUE_REGISTRY, engine_name, "dialogue")
    # half_duplex = mute the mic while MYRA speaks. DEFAULT TRUE: it's the
    # robust turn-taking behaviour — on speakers, even with AEC, residual echo
    # was keeping the mic's VAD triggered so the next listen never ended and
    # she "stopped responding." Muting during TTS removes that entirely. The
    # cost is no spoken barge-in; set audio.half_duplex_during_tts: false
    # (best with headphones) to get interrupt back.
    half_duplex_cfg = cfg.get("audio", "half_duplex_during_tts", default=None)
    half_duplex = True if half_duplex_cfg is None else half_duplex_cfg

    return _attach_wake(_attach_commands(dialogue_cls(
        mic, stt, llm, tts, memory, persona, sr,
        half_duplex=half_duplex, agent=agent, sink=sink,
        silence_checkin_s=float(
            cfg.get("audio", "silence_checkin_s", default=25) or 0),
    ), cfg), cfg)
