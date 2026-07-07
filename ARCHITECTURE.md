# MYRA — Architecture

One page to map the whole system. Read [README.md](README.md) first.

## The shape

```
                    ┌──────────────  Swift shell (mac/) ─────────────┐
                    │  MyraView (ring) · TranscriptView (testing)    │
                    │  PointerOverlay (A7) · CoreProcess (launcher)  │
                    └───────────────▲────────────────────────────────┘
                                    │ ws://127.0.0.1:8765 (bridge.py)
┌───────────────────────────────────┴───────────────────────────────────┐
│                        PORTABLE CORE (core/)                          │
│                                                                       │
│  audio.py            dialogue.py                engines.py            │
│  mic → AEC → VAD → ──► ConversationState ◄────── STT (whisper_mlx)    │
│  endpointing           StreamingPipeline /       LLM (mlx, KV-cached) │
│  barge-in signal       FullDuplex / Text         TTS (kokoro /        │
│                        engines                        elevenlabs)     │
│                            │                                          │
│                            ▼                                          │
│  affect.py ──mood──►  turn orchestration  ◄──recall/facts── memory.py │
│                            │                                (SQLite)  │
│                            ▼                                          │
│  agent.py  ──►  security.py (DENY/CONFIRM/ALLOW)  ──►  audit.py       │
│      │                                                                │
│      ▼                                                                │
│  tools.py (web, files, stocks, feedback) · macos_tools.py (Notes,     │
│  Calendar, shell, see/point screen) · mcp_client.py (external MCP)    │
│  vision.py (Qwen2-VL: describe + locate for A4/A7)                    │
└───────────────────────────────────────────────────────────────────────┘
```

## The invariants (why the code looks the way it does)

1. **No hardcoding.** Every model name, threshold, and capability lives in
   `config.yaml`; implementations are looked up in `factory.py` registries.
   Adding an engine = one class + one registry line + config.
2. **Portable core / thin adapter.** `core/` never imports AppKit or calls
   `osascript` except inside `macos_tools.py`, which no-ops off-Darwin. The
   Swift shell only renders events from `bridge.py` — all intelligence is in
   the core, so a Linux shell is a UI port, not a rewrite.
3. **Append-only conversation state.** `ConversationState.messages` is only
   ever appended to (compaction is rare + explicit) — this is what lets the
   LLM keep an incremental KV cache (~10s prompt eval → <1s per turn). If
   you rewrite history, you pay a full re-eval; the cache detects and
   recovers, but don't.
4. **The model is never trusted.** Tool calls are classified in code
   (`security.py`): protected paths are DENY (no override), destructive
   actions are CONFIRM (spoken yes), everything is audit-logged
   (hash-chained, tamper-evident). Guardrail *nudges* in `dialogue.py`
   mechanically enforce follow-through (stalls, fake promises, wrong tool
   for stock/temporal queries) — behavior we require, not request.
5. **Truthful memory.** Only what the user actually HEARD is persisted
   (interruptions truncate; stage directions/tool machinery stripped).
   Poisoned rows are quarantined (`hidden`), never deleted — the hash chain
   stays verifiable. Identity facts need strong evidence to change.
6. **Experiments are isolated.** Model evaluations get their own venv under
   `experiments/` — a candidate model's dependencies must never break the
   product env (learned the hard way, twice).

## Turn lifecycle (voice)

1. `listen_utterance` — mic frames → AEC → energy VAD; streaming STT feeds
   partials; **semantic endpointing** extends patience when the transcript
   ends mid-thought; silence timeout hands off to the silence turn.
2. `begin_turn` — affect nudged; context block built (date grounding, mood,
   facts, vector recall, temporal-search hint); appended to state.
3. `_run_rounds` — LLM streams; sentences → synth worker → play worker
   (pipelined); tool calls parsed → cage → executed → results appended;
   nudges fire on stalls/misses; bounded by `max_tool_rounds`.
4. `end_turn` — spoken text persisted + embedded; UI events emitted;
   mic state reset (preserving the user's interrupting words on barge-in).

## Test strategy

`tests/convo_test.py` is the regression battery: the full brain (real LLM,
memory, agent, cage) driven in text mode, asserting on behavior that has
broken before. Every conversation-level bug we've hit gets pinned there.
Run it before every commit. Audio-layer changes still need ears.
