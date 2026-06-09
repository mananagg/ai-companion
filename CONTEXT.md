# CONTEXT.md — how we got here (chat → Code handoff)

This distills the planning conversation so Code starts with full context. It's
the "reference this chat" bridge: decisions + the *why* behind them.

## The journey of decisions
1. **Started at "build an AI OS like *Her*."** Reframed: *Her*'s magic is the AI
   layer, not the kernel. Never write a kernel — build on top of an existing OS.
2. **OS-first → app-first.** The OS doesn't change the *product*, only the
   *packaging*; ~90% of the work is identical. So build a downloadable app first,
   get it in front of users, and let it *become* the OS later (swap platform
   adapter + add a boot/image layer). The Linux OS is the long-arc, optional track.
3. **Linux-first → Mac-first.** Manan's real daily pain is Siri (hands back links,
   doesn't converse). macOS is closed, so a custom "OS" can't ship on Mac anyway —
   which is fine, because Mac-first *means* a downloadable app, the better path.
   Apple Silicon + MLX is ideal for fast local inference. (Important correction:
   Windows is NOT Linux-based; iOS is the worst first target — sandboxed, no
   always-on mic + system control, App Store forbids it. iPhone = companion app
   later, not the OS.)
4. **Lag concern resolved.** "No lag" = **local inference**, NOT "an OS." A local
   app already has zero cloud lag. Go local-first hybrid: conversation local,
   cloud only when an action needs it.
5. **The key technical insight — full-duplex.** Real human conversation is
   concurrent listen/think/speak, not turn-based. The goal is full-duplex
   (PersonaPlex/Moshi-class S2S), not just a faster pipeline. Build the dialogue
   layer swappable: streaming pipeline now → full-duplex later. Prefer
   Thinker/Talker so the LLM keeps tool-calling + memory.

## Competitive landscape
- **Clicky** — Mac buddy, productivity framing, screen-aware, ships now.
- **OpenClaw** — viral (200k+ stars) local open-source agent; full system access,
  memory, model-agnostic, personality "soul" — but **text/chat-app-mediated**
  (WhatsApp/Telegram/etc.), no real-time voice. It's the "hands," reusable as a
  reference/component.
- **Our gap-in-the-middle:** voice-first + full-duplex + relationship feel on top
  of OpenClaw-style hands = "OpenClaw on steroids." Unbuilt. That's the wedge.

## Product decisions locked
- Platform order: **macOS app first** → Windows → (iPhone companion app) → Linux OS.
- **Voice-first**: keyboard is an optional peripheral.
- **Soul = relationship/continuity** (the *Her* angle), principle-driven personality.
- **Security ABSOLUTE / privacy BEST-EFFORT** (don't let privacy purism block features).
- **No hardcoding**, everything swappable, portable core + thin adapter.
- Dev box: **Apple M4, 16 GB** → dev-default a quantized ~3–4B model; product is
  hardware-adaptive.

## Where we are
Stage A0 (setup) + Stage A1 (streaming voice loop) — this repo. Next per blueprint:
A1.5 (silero VAD + Kokoro TTS + echo cancellation), A2 (encrypted memory + vector
recall), A3 (MCP actions).
