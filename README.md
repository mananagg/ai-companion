# MYRA — a voice-first AI companion for macOS  *(beta)*

Inspired by the OS in *Her*: a buddy you **talk** to, that **remembers you**,
holds a **natural full-duplex conversation**, and **gets real work done** on
your Mac — locally, privately, with hard security guarantees.

**What makes MYRA different** (the wedge): persistent relationship memory +
full-duplex voice + agentic hands, in one presence. Not a chatbot with a mic
— a companion that starts fresh each morning, remembers your cat's name from
last month, interrupts gracefully, knows when you want silence, and can
search the web, manage your Notes/Calendar, or point at your screen while
she explains it.

## Install (Apple Silicon Mac)

```bash
git clone <this-repo> && cd ai-companion
./setup.sh              # or ./setup.sh --models to pre-download everything
.venv/bin/python run.py
```

Full-duplex is the default — just talk, and interrupt her whenever you like.
Modes: `--ui` (the floating ring, drawn in-process) ·
`--text` (keyboard) · `--turn-based` (mic muted while she speaks, if barge-in
is twitchy on speakers). All behavior is config-driven:
[config.yaml](config.yaml).

## What she can do today

- **Converse** — local LLM, ~1.5s turns (KV-cached), sentence-streamed voice,
  spoken interruption (`--duplex`), silence understanding (checks in softly
  or gives you space), mood that persists and colors her tone.
- **Remember** — facts about you (guarded against mishears), semantic recall
  of past conversations, fresh session starts with continuity on offer.
- **Act** — web search, live stock quotes, read/write files (sandboxed),
  Apple Notes / Reminders / Calendar, open apps, gated shell, screen
  awareness + on-screen pointing (opt-in), any MCP server you add. Every
  action passes a security cage: hard denylist on secrets/credentials,
  confirm-before-harm by voice, tamper-evident audit log.
- **Operate the machine** — open sites and apps, drive the browser (your real
  one, with your logins), search and click inside native apps. Takeover is a
  bounded session: one spoken confirm, a step budget, a timeout, and every
  action still screened. Needs macOS **Accessibility** permission for the app
  running her (System Settings → Privacy & Security → Accessibility) —
  reading the screen and *typing into apps* are separate grants.
- **Be someone** — personality is layered: `persona.md` is the fixed soul,
  `personas/*.md` are swappable styles (`persona.preset` in config), and she
  adapts on top of that. Tell her "be blunter" or "act like a coach" out loud
  and it persists across restarts. New personalities are just new `.md` files.
- **Give feedback** — tell her "feedback: …" and it lands in
  `~/.ai-companion/feedback.md`. Beta testers: please send that file back.

## What's honest about this beta

- **Voice tone is flat** (local Kokoro). Contextual prosody exists (ElevenLabs
  optional: `export ELEVENLABS_API_KEY=…` + `tts.engine: elevenlabs` — only
  the reply text leaves the device) but no open local model does it real-time
  on M-series yet ([measurements](experiments/csm/README.md)).
- **The brain is cloud by default** (Claude Sonnet 5, ~2s turns); the local 7B
  is the offline fallback and is noticeably weaker at choosing among many
  tools. Only conversation context goes up — memory stays on your machine.
  Anything that must be exact (prices, weather, headlines) is fetched by code
  before the model speaks, so it phrases facts rather than recalling them.
- **STT mishears names**; spelling it out ("M-A-N-A-N") corrects her durably.
- Runs as a login service (`run.py --install-service`); the ring is drawn
  by the core itself. macOS needs a one-time Microphone grant for
  `~/Applications/MYRA.app` or she hears nothing — see COMMANDS.md.

## The codebase in one look

See [ARCHITECTURE.md](ARCHITECTURE.md) for the full map. Short version:

```
run.py                 entrypoint (voice / duplex / text / --ui)
config.yaml            ALL behavior + engine selection (no hardcoding)
persona.md             her soul — principle-driven, never canned
core/                  portable engine (knows nothing about macOS)
  dialogue.py            conversation strategies + turn orchestration
  engines.py             STT/LLM/TTS implementations (all swappable)
  memory.py              SQLite memory: turns, facts, affect, vectors
  affect.py              mood engine (valence/energy/… → tone + pace)
  agent.py, tools.py     gated tool loop + native tools
  security.py, audit.py  the cage: denylists, risk tiers, hash-chained log
  macos_tools.py         AppleScript tools + screen awareness/pointing
  mcp_client.py          Model Context Protocol client (ecosystem tools)
  audio.py               mic, VAD, endpointing, echo cancellation
  bridge.py              WebSocket event bridge to the UI
  overlay.py             the ring, drawn in-process via PyObjC/AppKit
  wake.py                wake word + speaker verification (asleep by default)
  service.py             login service + the .app bundle macOS needs
  music.py               play/pause/skip across Spotify, Apple Music, web
  commands.py            deterministic zero-token intents
tests/                 conversation regression battery (run on every change)
experiments/           isolated model evaluations (Moshi, CSM) + findings
```

Principles: **portable core + thin adapter** (the app becomes a Linux OS
later by swapping the shell) · **everything swappable via config** ·
**security absolute, privacy honest** · **MYRA is the orchestrator** — one
soul, many specialist faculties.

## Roadmap

Full plan: [AI-OS-Project-Blueprint.md](AI-OS-Project-Blueprint.md).
Next: proactivity → beta cohort → expressive local voice (own fine-tune)
→ steerable full-duplex Talker → "Show Me" screen teaching (A7, started).
