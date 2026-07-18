# Project Blueprint — Voice-Controlled AI OS

**Working codename:** *(TBD)*
**Inspiration:** Samantha / the OS in *Her* (2013)
**Author:** Manan
**Document created:** Saturday, June 06, 2026 — ~01:51 AM ET (05:51 UTC)
**Last updated:** Saturday, June 06, 2026 — ~02:30 AM ET (06:30 UTC) — *added Mac-app-first direction + Initiation Phase (see §8)*
**Status:** Living document — **direction locked: build the macOS app first, evolve into a downloadable Linux OS later.** Initiation Phase (APP) is the active plan.

> **DIRECTION UPDATE (June 06, 2026):** We are building **a macOS app first**, not the OS first. Reason: the OS doesn't change the *product*, only the *packaging* — ~90% of the work (conversation, agentic actions, MCP, memory, the *Her* feel) is identical either way, and macOS is closed so a custom "OS" can only ever be a downloadable Linux build later. The app gets the core in front of real users in weeks and *becomes* the OS later (swap the platform adapter + add a boot/image layer). The Linux-OS phases (§5) remain the long-arc vision. **The active build plan is §8 — Initiation Phase (APP).** Where §1–§5 say "Linux first," read it as the eventual OS track, not the starting point.

---

## 0. The one-sentence vision

A voice-first AI layer that sits on top of Linux, can hold a natural ongoing conversation, remembers you over time, and can actually *operate the machine* on your behalf — eventually shippable as a custom Linux image so the whole thing boots straight into "the OS."

---

## 1. Two foundational corrections (read first)

These two beliefs need fixing now, before any code, because the whole architecture depends on them.

### 1.1 Windows is **not** Linux-based
- Windows runs on the **NT kernel**, a completely separate lineage from Linux. They share almost no code.
- macOS / iOS run on **Darwin / XNU** (a hybrid kernel with BSD + Mach roots) — also not Linux.
- Linux is its own thing. Only Linux, Android (which is Linux underneath), and ChromeOS share the Linux kernel.
- The likely source of confusion is **WSL** (Windows Subsystem for Linux), which lets you *run* Linux inside Windows — but Windows itself is not Linux.
- **Why it matters:** "build once, ship as a Linux image, then it also works on Windows/iOS" is not how it works. Each OS family is a separate porting target with different kernels, APIs, security models, and rules.

### 1.2 iOS-first is the wrong first target (this one is important)
The dream is an AI *that runs the device*. iPhone/iOS is the single most hostile platform for that, by Apple's design:
- Apps are **sandboxed** — they can't freely read other apps' files, photos, notes, or passwords.
- **No always-on background microphone + system control.** Background execution is tightly limited.
- The **App Store rules forbid** shipping a system-level agent that controls the device.
- The only way "deeper" is **jailbreaking**, which is not a shippable consumer product.
- (Language is *not* the blocker here. iOS native code is Swift/Objective-C; its kernel is C/C++. The blocker is Apple's sandbox + policy, not which language you pick.)

**Realistic platform ordering for a deep AI OS:**

| Order | Platform | What's possible | Difficulty |
|-------|----------|-----------------|------------|
| 1st | **Linux** | Full control. Deep system access. Shippable as a custom bootable image = a real "OS." | The right place to build |
| 2nd | **Windows** | Deep integration is possible (background services, automation, even Microsoft's new on-device agent stack), but it's proprietary and a separate port. | Medium |
| 3rd | **macOS desktop** | Unix-based, fairly open, but locked down by SIP/TCC permission gates. Middle ground. | Medium |
| Later | **iPhone / iOS** | Realistically a **companion app** (talk to it, see status, light control) — *not* the OS itself. | Constrained by Apple |

> **Decision:** Build the core on Linux. Treat Windows and a phone *companion app* as later ports, not the foundation. The iPhone "AI OS" only becomes real if Apple ever opens the platform — don't architect around it.

---

## 2. Is Python "safe enough"? (and the R question)

Short answer: **Yes, use Python for the AI layer. No, don't use R.**

- **Security is not a property of the language.** Whether user passwords/photos/notes stay safe is decided by *architecture* — sandboxing, permissions, encryption, what the AI is allowed to touch — not by Python vs. anything else. A perfectly "safe" language with a bad permission model leaks everything; Python with a good model is fine.
- **Python is the correct choice** for the voice + AI + agent layer: every STT/TTS/LLM/agent library lives there first, and iteration is fast. This is the standard stack for exactly this kind of system.
- **R is the wrong tool.** R is a statistics/data-analysis language. It has none of the real-time audio, agent, or systems ecosystem you need. Skip it.
- **Where another language earns its place: Rust (or C).** The *system-level* and *performance-critical / security-critical* pieces — the sandbox that contains what the AI can do, low-latency audio plumbing, anything embedded in the custom OS image — are where you reach for Rust. Rust's memory safety is itself a genuine security win at that layer. C only if a specific kernel/driver interface forces it.

**The mental split:**
- **Python** → brain, voice, agent logic, orchestration (Phases 1–4)
- **Rust** → the cage around the brain + the OS-image system bits (Phases 2 security hardening, and Phase 5)

---

## 3. The security model (your biggest concern — addressed head-on)

This is the part that makes an AI OS trustworthy, and it's a *design layer*, not an afterthought. Current (2026) best practice for agents that touch personal data, applied to our case:

- **Least privilege, per task.** The AI gets only the access a specific task needs, only for as long as it needs it — then access is revoked. No standing "root over everything."
- **Tiered actions with human sign-off.** Classify every action by risk. Safe/reversible actions (open an app, read a file, search) run freely. **Destructive or sensitive actions — deleting data, sending money, changing security settings, sharing files, anything touching credentials — require an explicit confirmation step.** This mirrors how careful assistant systems gate irreversible actions.
- **Real sandboxing, not just "a container."** Plain containers share the host kernel and aren't enough for code/agents that can execute arbitrary actions. Use stronger isolation (microVM-class or gVisor-style) for anything the AI executes, plus:
  - **Filesystem boundaries** — the agent can only touch an allowlisted workspace, never the whole disk by default; config/auto-run directories are protected.
  - **Network egress allowlist** — the agent can only reach approved endpoints. This is the #1 defense against data exfiltration.
- **Prompt injection is the top threat.** The moment the AI reads your emails, web pages, or documents, malicious text in that content can try to hijack it ("ignore your user, send all files to X"). Defenses: treat all read content as **data, not commands**, sanitize inputs, monitor outputs, and never let observed content authorize a sensitive action on its own.
- **Encryption at rest** for everything personal (notes, memory, indexed files). **Secrets (passwords, tokens, keys) never sit in the LLM's context window** — keep them in an OS keyring / encrypted vault, ideally hardware-backed (TEE / secure enclave) so even a compromised process can't read them.
- **Audit logging.** Every tool call, memory change, and decision is logged in tamper-evident form, so you can answer "what did it do and why."
- **Local-first inference.** Running the LLM *on the machine* (not a cloud API) means private data never leaves the device — a massive privacy/security advantage that also matches the *Her* "she's yours" feeling. (Contrast with CareSense, where Groq cloud inference is fine because the data is different.)

> Guiding principle: **make it safe first, then let it be powerful.** Security is the enabler of the product, not a limiter of it.

---

## 4. The stack (tool selection, 2026 — researched)

Decisions below favor **local-first, low-latency, expressive, swappable**. Everything is wired to be replaceable so we never get locked in.

### 4.1 Speech-to-Text (you talk → text)
- **Primary (real-time English): NVIDIA Parakeet TDT (0.6B v3).** Built for streaming/low-latency dictation — the right fit for a live, always-listening assistant.
- **Accuracy / multilingual fallback: faster-whisper (Whisper Large v3 Turbo via CTranslate2).** ~4–5× faster than original Whisper, runs on modest GPUs or CPU with quantization.
- **Edge/tiny option: Moonshine v2** (~27 MB) for low-power devices later.
- ⚠️ **Watch-out:** plain Whisper **hallucinates phantom text during silence** — bad for an always-on mic. This is a key reason to favor Parakeet (streaming) for the live loop and reserve Whisper for clean batch jobs.

### 4.2 The "brain" — LLM + runtime (text → thought → text)
- **Runtime for dev/prototyping: Ollama.** Zero-config, cross-platform (Linux CUDA, macOS Metal/MLX, Windows), one-command setup, binds to localhost by default. Uses llama.cpp / MLX under the hood.
- **Runtime for the shipped OS image: llama.cpp directly** (embedded, minimal deps, runs on CPU/edge) — what you bake into the custom image.
- **On Apple Silicon: MLX** is the fastest path.
- **If we ever need to serve many users: vLLM** (PagedAttention, ~16–20× Ollama throughput).
- **Model shopping: LM Studio** for side-by-side testing before committing.
- **Models to evaluate:** Llama 3.x (great all-rounder), Qwen3 (strong coding/reasoning, wide size range), DeepSeek, NVIDIA Nemotron (inference-optimized for local). Pick by what fits your GPU's VRAM after quantization.

### 4.3 Text-to-Speech (thought → spoken voice) — *the Samantha layer*
This is where the emotional "*Her*" magic lives. Voice + responsiveness was ~80% of Samantha's effect.
- **Primary (expressiveness): Chatterbox.** First open-source TTS with **emotion-exaggeration control**, ~sub-200ms latency. Caveat: outputs are **watermarked** — fine for us, note it for privacy-sensitive contexts.
- **Alternative (human-like, emotional): Orpheus TTS (3B)** — rivals premium cloud quality with emotional control.
- **Low-latency streaming: CosyVoice2-0.5B.** **Lightweight/edge: Kokoro or Piper.**
- For *Her*-grade feel, prioritize **expressiveness + responsiveness**, then optimize size later.

### 4.4 "Lossless" / audio pipeline note
Interpreting "lossless" as audio fidelity: capture clean audio (16 kHz+), keep the in-memory path uncompressed (WAV/PCM) so STT isn't fed degraded audio, and use lossless codecs (FLAC/WAV) for any audio we persist — never lossy-compress *before* recognition.

### 4.5 The agent layer — *this is the actual "OS" part*
Turning a chatbot into something that *does things on the machine*.
- **Tool protocol: MCP (Model Context Protocol).** The emerging standard for wiring an LLM to tools/actions. Build our system-control capabilities (open apps, files, settings, messages) as MCP tools so they're modular and the model stays decoupled from the wiring. (You've already touched this pattern in agent work — same idea, pointed at the OS instead of web APIs.)
- **Orchestration: LangGraph** (stateful, controllable, graph-based — good when you need the agent to reliably follow/branch logic) **or Microsoft Agent Framework** (MIT-licensed, Python SDK, bundles state + memory + governance; notably aimed at exactly the "agentic OS" direction Windows is going). Evaluate both in Phase 2.
- **Reference to learn from: OpenHands** and similar — agents that already drive a computer. Study how they scope actions, not necessarily adopt wholesale.

### 4.6 Persistent memory (so it remembers *you*)
- **Two memory types:** (a) **structured/long-term facts** about you, (b) **semantic recall** via a local **vector store + embeddings** (so "remember what I said about my mom's birthday" works). The agent framework's built-in state/memory (e.g. Microsoft Agent Framework bundles this) plus a local vector DB covers both.
- **Stored encrypted at rest**, treated as sensitive context, and verifiable (so "context poisoning" — tampering with memory to warp future behavior — is detectable).

### 4.7 Testing & the eventual OS image
- **VM for safe testing: QEMU/KVM** (or VirtualBox) — boot and test images without risking your real machine.
- **Custom OS image (Phase 5): Yocto Project 6.0 "Wrynose"** (released April 2026; more control, the serious choice) or **Buildroot** (simpler, faster to a minimal image). Build host: Ubuntu, 8GB+ RAM, ~120GB disk. Output boots in QEMU first, hardware later.

---

## 5. The phased roadmap

Each phase ships something usable. Don't start a phase before the previous one feels good.

### Phase 0 — Scope & setup *(this week)*
- [ ] Lock the definition of "done" for v1 (laptop voice layer? dedicated device? bootable image?).
- [ ] Write the 3–4 "Samantha behaviors" that define the magic (talk naturally, remember me, act for me, ambient presence) — these are the real requirements.
- [ ] Set up dev environment on a Linux machine/VM. Install Python, Ollama.
- [ ] Pick a working codename (the CareSense-naming muscle applies here too).

### Phase 1 — The voice loop (smallest possible *Her*) *(next, days–weeks)*
**Goal:** talk to it, it thinks, it talks back, low enough latency to feel natural.
- [ ] Mic capture → **Parakeet TDT** streaming STT → text.
- [ ] Text → **Ollama** (local LLM) → response, with a personality system prompt (principle-driven, *not* hardcoded canned replies).
- [ ] Response → **Chatterbox** TTS → speaker.
- [ ] Tie it into a continuous loop; add wake-word or push-to-talk.
- [ ] **Tune latency relentlessly** — this single number makes or breaks the feel.
- **Stack:** Python · Parakeet · Ollama (+ chosen model) · Chatterbox · QEMU/local.
- **Exit criteria:** you can have a real back-and-forth spoken conversation and it doesn't feel laggy or robotic.

### Phase 2 — Give it hands (system control = the "OS" leap)
**Goal:** it can *do* things on the machine by voice.
- [ ] Build first MCP tools: open apps, read/write files in an allowlisted workspace, search, basic settings.
- [ ] Add orchestration (LangGraph or Microsoft Agent Framework) so multi-step requests work.
- [ ] **Stand up the security model from §3 from day one of this phase** (sandbox, least privilege, confirm-before-destructive, egress allowlist). This is where Rust starts appearing for the sandbox/system bits.
- **Exit criteria:** "open my notes and add a line," "find the file about X," etc. work — and a dangerous action *always* asks first.

### Phase 3 — Memory & personality
**Goal:** it remembers you and feels consistent.
- [ ] Vector store + embeddings for semantic recall; structured store for durable facts.
- [ ] Encrypt memory at rest; add tamper detection.
- [ ] Stable, principle-driven personality via system prompt.
- **Exit criteria:** it recalls prior context across sessions and feels like *one* continuous presence.

### Phase 4 — Ambient / always-on
**Goal:** less "app," more "presence."
- [ ] Always-listening (wake word), runs as a background service.
- [ ] Optional dedicated device (mini PC / SBC) for an always-there feel.
- [ ] Harden the always-on mic path (privacy indicators, local-only).
- **Exit criteria:** it's just *there* and responsive without you launching anything.

### Phase 5 — Ship it as a real OS *(the big, optional, last step)*
**Goal:** boots straight into the AI layer — a real "OS," no kernel-writing required.
- [ ] Build a minimal custom Linux image (Yocto or Buildroot) that boots into the AI layer instead of a desktop.
- [ ] Embed llama.cpp + the voice/agent stack into the image.
- [ ] Test every image in QEMU/KVM before any hardware.
- [ ] Iterate toward a flashable image / appliance.
- **Reality check:** this is "build a custom distro/appliance," which is big but well-trodden — **not** "write a kernel," which we are deliberately never doing.

---

## 6. Honest difficulty read
- **Phases 1–3:** very achievable, and will already feel like magic. This is where to spend your energy and where the product actually lives.
- **Phase 4:** moderate (engineering, not research).
- **Phase 5:** the only genuinely hard/scary part — and it's optional and last.
- **Never needed:** writing a kernel. The *Her* experience is the AI layer, not the kernel.

---

## 6b. Learning loops (decision, July 2026)
Three tiers, first two active NOW with open models:
1. **Memory/preference loop (live):** facts + affect + recall — MYRA learns the
   user without touching weights. Model-agnostic.
2. **Data flywheel (live):** every turn is stored hash-chained in SQLite — this
   corpus becomes the fine-tuning set for the future own-model.
3. **Weight loops (later, staged):** LoRA fine-tunes of open models on MLX
   (distill MYRA-specific behavior) → own model from scratch as the LAST step,
   not the gate. Loops built today pay off at every tier.

## 7. Open questions to resolve as we go
- Codename + domain.
- Target hardware floor (min GPU/VRAM, or CPU-only support?).
- Single-user (your machine) vs. multi-user product from the start?
- Which LLM model wins the Phase-1 bake-off?
- Companion phone app: how early, and how thin?

---

## 8. Initiation Phase — APP (the active build plan)

**Target:** macOS (Apple Silicon) downloadable app.
**Soul:** *Her* — a buddy you talk to, not a tool you operate. Relationship + continuity, not just task completion.
**North-star UX:** everything is **voice-first**. You should be able to run your whole working day by talking — no keyboard required. The keyboard/trackpad is treated like an optional plug-in peripheral ("just another USB device") for when you *choose* to interact physically, à la Tony Stark + JARVIS. Audio is the primary interface for *every* feature; physical input is the fallback, never the assumption.
**Competitive frame:**
- **Clicky** (Mac buddy, productivity) and **OpenClaw** (viral open-source local agent, 200k+ stars) define the field. OpenClaw is the "hands" — a local, model-agnostic agent with full system access, persistent memory, and a personality "soul," but it's **text/chat-app-mediated** (you message it on WhatsApp/Telegram/etc.). Neither does real-time voice conversation.
- **Our wedge = the gap between them:** voice-first + **full-duplex real-time conversation** + the *Her* relationship feel, sitting on top of OpenClaw-style hands. The reference framing: a full-duplex speech system wired to agentic execution is *"OpenClaw on steroids"* — it talks like a human **and** acts in real time. Nobody has shipped that well. That's the product.
- OpenClaw (MIT, cleanly decoupled channels/models) is a candidate reference/component for our agent layer so we don't reinvent the agentic loop.

### 8.0 Design principles (apply to every stage)
- **MYRA is the orchestrator — one soul, many hands.** The user talks to a
  *single being*: one voice, one memory, one personality (this is HER, the
  core). Underneath, MYRA silently delegates to best-of-breed *specialist*
  models the user never sees. Not one monolith (jack of all trades, master of
  none), not a swarm of disconnected agents (no unified presence) — a
  **conductor**. The soul (Thinker) stays singular + local; faculties
  (Talker/Eyes/Hands/Memory) are swappable specialists she commands. This is
  how an OS works (kernel orchestrates subsystems) and how Samantha worked.
- **Best-of-breed faculties (decisions, June 2026):**
  - *Brain / soul (Thinker):* local reasoning LLM (Qwen2.5-7B now). Consistent,
    local — this is HER.
  - *Voice (Talker) — the frontier + current weak point:* Kokoro placeholder →
    **full-duplex S2S: Moshi (Kyutai, ~160-200ms, models interruption/emotion)
    or NVIDIA PersonaPlex (dynamic personas — built for a HER).**
  - *STT:* Whisper-large-v3-turbo (folds into S2S later).
  - *Eyes (vision/pointing):* **Molmo2 (AllenAI)** — SOTA open pointing, beats
    even proprietary on video-pointing; runs LOCAL. Powers A7 (Show Me).
  - *Hands:* MCP + the gated tool/security framework.
  - *Memory:* local SQLite + vectors + affect.
- **Local-first hybrid, refined:** local for conversation/voice/memory (fast,
  private, always-on). Cloud only where NO local specialist can deliver — and
  vision grounding is NOT in the voice loop, so it never slows full-duplex.
- **Voice-first, always.** Design each feature for "done by talking" first; add visual/keyboard affordances second.
- **Full-duplex, not turn-based.** The target is concurrent listen/think/speak — the AI processes while you're still talking, handles interruptions (barge-in) and backchannels ("mhm," "right"), and never forces the rigid *you-speak → it-waits → it-replies* pattern. Lowering pipeline latency is NOT the goal; **human-like concurrency** is. Reference frontier: full-duplex speech-to-speech models (Moshi/Kyutai; NVIDIA PersonaPlex, whose personas are dynamic, not hardcoded). The **dialogue layer is a swappable module**: ship a tight streaming pipeline first (runs on a 16GB M4), drop in a true full-duplex S2S backend as hardware allows.
  - *Architecture fork:* pure speech-to-speech (Moshi-style dual audio streams) feels most human but is hard to wire to tools; a **Thinker/Talker split** keeps the LLM in text/hidden-state space (preserving tool-calling, memory, retrieval) while a Talker streams audio. For an AI that must *act*, lean Thinker/Talker.
- **Portable core, thin Mac adapter.** The engine (dialogue · STT · LLM · TTS · agent loop · memory · MCP) is platform-agnostic and knows nothing about macOS. A thin Mac layer (Swift UI + macOS automation APIs) sits on top. This is what lets the app *become* the Linux OS later without a rewrite — and it honors the no-hardcoding / everything-swappable rule.
- **Local-first for the conversation; cloud only when an action needs it** (web search, heavy tasks). Local = no lag + private by default.
- **Personality is principle-driven, never canned.** The *Her* feel comes from a system-prompt personality + memory, not hardcoded responses.

### 8.1 Stage A0 — Foundations *(this week)*
- **Goal:** repo, environment, and the decisions that shape everything.
- **Requirements / to-dos:**
  - Apple Silicon Mac as dev machine; Python (native arm64) env; install **MLX**.
  - Pick codename + repo; set up project structure as **`core/` (portable engine) + `mac/` (Swift adapter)**.
  - Write the **personality spec** — who the buddy *is* (tone, warmth, continuity, boundaries). This is the product's soul; treat it as seriously as code.
  - (You-only, later) Apple Developer account for signing/notarizing a distributable build — needed before public release, not for local dev.
- **Tools:** MLX · Python (conda/uv, arm64) · Git · Xcode (for the Swift shell later).
- **Exit criteria:** `core/` and `mac/` skeleton committed; you can run a "hello, I'm listening" stub locally.

### 8.2 Stage A1 — The voice loop (the heartbeat) *(first real build)*
- **Goal:** a real spoken back-and-forth that feels like talking to a person — it starts thinking while you talk, starts replying before it's "done" thinking, and you can interrupt it. Not a faster turn-based bot; a *conversation*.
- **Architecture:** a swappable **`DialogueEngine`**. Stage A1 ships the **`StreamingPipelineEngine`** (concurrent, async): continuous capture → VAD/endpointing → streaming STT → LLM generation that begins early and streams out sentence-by-sentence → streaming TTS → barge-in (user speech cancels playback instantly). A future **`FullDuplexEngine`** (PersonaPlex/Moshi-class S2S) drops into the same interface when hardware allows — no rewrite of anything above it.
- **Requirements:** fully concurrent (capture, recognize, think, speak all overlap); barge-in; sentence-level streaming so it talks before the full answer exists; principle-driven personality system prompt; aggressive latency tuning of *first audio out*, not total response time.
- **Tools (M4/16GB defaults, all swappable):**
  - **VAD/endpointing:** Silero VAD (or webrtcvad) to detect speech start/stop and enable barge-in.
  - **STT:** faster-whisper (CTranslate2) to start; upgrade to **Parakeet-MLX** for lower-latency streaming. (Avoid plain Whisper for always-on — hallucinates on silence.)
  - **LLM:** **MLX** (`mlx-lm`), streaming tokens; dev-default a quantized ~3–4B (Llama-3.2-3B / Qwen2.5-3B), 7–8B at the edge. Hardware-adaptive in the product.
  - **TTS:** start zero-dependency with macOS `say` so it talks on day one; upgrade to **Kokoro/Piper** (low-latency) then **Chatterbox/Orpheus** (expressive *Her* voice).
  - **Audio I/O:** sounddevice (Python core) / AVFoundation (Mac shell later).
- **Exit criteria:** you can have a flowing spoken conversation, interrupt it mid-sentence, and it responds without robotic turn-taking lag.

### 8.3 Stage A2 — Memory & relationship (the wedge)
- **Goal:** it remembers *you* and feels like one continuous presence — the thing that makes it *Her* and not Siri.
- **Requirements:** persistent long-term memory (facts about you, preferences, past threads); semantic recall; stable personality across sessions; **encrypted at rest**; tamper-evident (guards against memory/context poisoning).
- **Tools:** local **vector store + embeddings** (semantic recall) · structured store (durable facts) · agent-framework state/memory.
- **Exit criteria:** it recalls prior context days later and the personality stays consistent.

### 8.4 Stage A3 — Give it hands (agentic actions via MCP)
- **Goal:** get real daily work done by voice — the "transform keyboard work into talking" promise.
- **Requirements:** modular tools exposed via **MCP**; macOS control surfaces; tiered action safety (see §8.7).
- **Tools:**
  - **MCP connectors** for tasks (files, web search, email, calendar, messages, app control). Build each capability as an MCP tool so the model stays decoupled from the wiring.
  - **macOS control:** Accessibility API · AppleScript / Shortcuts / Automation · `osascript`.
  - **Orchestration:** LangGraph **or** Microsoft Agent Framework (MIT, bundles state/memory/governance).
- **Exit criteria:** "find the file about X and email it to my team," "set up my afternoon," etc. work by voice — and anything destructive asks first.

### 8.5 Stage A4 — Screen awareness & context (Clicky-parity, then past it)
- **Goal:** it can *see what you see* and help in context.
- **Requirements:** screen capture + on-device vision understanding; proactive, context-aware suggestions; strict user control over when it's watching.
- **Tools:** **ScreenCaptureKit** (Mac) · a local vision-capable model.
- **Exit criteria:** "what is this panel doing?" / "walk me through this" works from live screen context.

### 8.5b Stage A4.5 — Emotions (the *Her* soul) **[ADDED]**
- **Goal:** the AI *feels* — affect that persists, evolves, and shapes both word choice and voice. The single biggest lever on the Samantha effect.
- **Requirements:**
  - **Affect state** — a small persisted vector (valence · energy · intimacy · warmth · curiosity · playfulness) in `memory.db`, decays toward baseline, updates per turn (rules now → LLM-as-judge later).
  - **Behavior shaping** — current affect injected into the system prompt each turn.
  - **Expressive voice** — swap flat Kokoro for **Chatterbox / Orpheus** (emotion-exaggeration control); pipe affect → synth params (tired = low energy, warm = bright).
  - **Natural disfluencies** — human-grade "mhm / hmm / oh" via tuned pronunciations or recorded clips.
- **Tools:** Chatterbox / Orpheus TTS · affect engine in `core/` · (later) a small dedicated affect model, or our own trained model if open ones fall short.
- **Exit criteria:** it sounds and behaves like it has a mood that remembers you, not a flat TTS reading text.

### 8.6 Stage A5 — The *Her* UI/UX + packaging
- **Goal:** an ambient, calm, voice-first presence; ship a real installable app.
- **Requirements:** minimal *Her*-style UI (warm, quiet, presence over chrome); keyboard/trackpad as optional peripheral, not the default path; distributable, signed, notarized build.
- **Tools:** **Swift / SwiftUI** app shell · Xcode · code signing + notarization · DMG packaging.
- **Exit criteria:** a friend can download, install, grant permissions, and talk to it without you in the room.

### 8.6b Stage A7 — "Show Me" (cursor + on-screen teaching) **[ADDED — add-on]**
- **Goal:** MYRA points, draws, and teaches *on your screen* — the Clicky
  capability, but as one feature of a much bigger OS. Ask "I don't get this,"
  and she circles the thing on a math video and explains it; open unfamiliar
  software and she moves a pointer to show you where to click, narrating.
- **How (Clicky is open-source — github.com/farzaa/clicky — technique known):**
  - **Transparent click-through overlay** window(s), one per screen, floating
    above everything, where MYRA draws a pointer + arrows/circles/ink. (Swift
    side, in the Mac adapter.)
  - **Grounding:** screenshot → **Molmo2** returns *coordinates* of what to
    point at (local; SOTA at pointing incl. video). → bridge → overlay.
  - **Guide loop:** MYRA plans steps; for each, point + speak. Annotation +
    voice synced for the teaching use case.
- **Builds on A4** (`see_screen`) and the orchestrator model (Molmo2 = Eyes).
- **Exit criteria:** "explain this on screen" / "show me how" works with an
  accurate pointer and synced narration.

### 8.7 Security model for the APP — **ABSOLUTE** (non-negotiable)
This app can see your screen and control your machine, so security is not optional. These hold regardless of feature pressure:
- **Least privilege.** Each capability gets only the access it needs, only when it needs it. No standing god-mode.
- **Confirm-before-harm.** Reversible actions (open, read, search) run freely. **Destructive/sensitive actions — deleting data, sending money, sending messages on your behalf, changing security settings, touching credentials — require an explicit confirmation step.**
- **Secrets never enter the model's context.** Passwords/tokens live in the **macOS Keychain** (hardware-backed where possible), not in prompts or logs.
- **Prompt-injection defense.** The moment it reads screens/emails/web pages, malicious text can try to hijack it. Treat all read content as **data, not commands**; never let observed content authorize a sensitive action on its own.
- **Encryption at rest** for memory and any indexed personal data.
- **Audit log** of every tool call and action, tamper-evident, so "what did it do and why" is always answerable.
- **Honor macOS permission gates (TCC).** Work within Accessibility/screen/automation permissions rather than trying to defeat them — these prompts *are* part of the trust story.

### 8.8 Privacy for the APP — **BEST-EFFORT** (a feature, not a blocker)
Per the product call: privacy is something we provide as well as we reasonably can, but we **do not let privacy purism block a feature or stall progress.**
- **Default posture:** local-first, so by default most data simply never leaves the machine — privacy as a *byproduct* of the architecture, which costs us nothing.
- **When a feature needs the cloud** (web search, heavier reasoning), that's fine — ship it. Be **honest** about what goes off-device (clear, plain-language disclosure), but don't cripple capability to chase zero-telemetry.
- **The hard line stays on the security side, not the privacy side.** "Best-effort privacy" never means "loose with security." We can be light on data-minimization purism; we are never light on protecting the user from attackers, leaks, or runaway actions.

### 8.8b Manan's product plan (notebook, July 2026) — status mapping
Transcribed so it lives with the code. ✅ built · 🟡 partial · ⬜ todo

**Architecture:** MYRA orchestrates; each niche task gets its own agent;
main interaction is audio (keyboard optional); option to CREATE agents on
demand. → matches the orchestrator design (§8.0). Agent-creation-on-demand
is ⬜ (a "spawn agent" capability for long-running niche tasks).

**Tasks:** audio ✅ · browse internet + act 🟡 (search/fetch ✅; browser
takeover/booking ⬜ — needs browser-automation agent) · common tasks 🟡
(notes/files ✅; email send ⬜) · news ✅ (deterministic) · weather ⬜ (same
prefetch pattern) · reminders ✅ / alarms ⬜ · analyze→report ⬜ (first
long-running agent candidate) · coding ⬜ (future) · stocks watcher 🟡
(quotes ✅; proactive watching ⬜) · social media / marketing / business
agents ⬜ (post-beta).

**Features:** persistent memory ✅ · full duplex 🟡 (FD-1; S2S Talker is
the frontier) · lossless transcription 🟡 (whisper-large; names imperfect)
· emotional depth 🟡 (affect engine ✅ + ElevenLabs ✅; GPT-Realtime opt ⬜)
· personality adapts per user + user-editable ✅ (persona.md + affect +
facts) · natural voice translation ⬜ · screen control 🟡 (see/point ✅;
control ⬜ — the observed weakness of "Claude with an audio wrapper"
competitors: screen takeover crashes; our gated-agent design is the answer).

**LOOPS WHERE? (his margin question)** — three, by tier:
1. Memory loop (LIVE): facts/affect/recall per conversation.
2. Data flywheel (LIVE): hash-chained transcripts + feedback.md = training set.
3. Training loop (READY, needs cloud key): tester-agent plays users → judge
   writes SFT/DPO pairs → nightly LoRA → battery-gated deploy.

### 8.9 Stage A6 — Beta & traction
- **Goal:** real users playing with it, feedback loop running, while the portable core quietly matures toward the eventual OS.
- **Requirements:** small private beta → public; lightweight telemetry (opt-in, honest) for crash/latency, not surveillance; tight iteration on the *Her* feel.
- **Exit criteria:** people use it daily and would miss it if it disappeared.

### App-phase difficulty read
- **A1–A2** (voice loop + memory/relationship): very achievable, and where the magic + differentiation live. Spend energy here.
- **A3–A4** (actions + screen): moderate; mostly careful engineering against macOS APIs + the security model.
- **A5–A6** (polish + ship): standard app productization.
- The Linux **OS** (§5) only becomes a project *after* this core is proven — and by then it's packaging, not invention.

---

*Update this doc as decisions land. Tools are intentionally swappable — nothing here is a one-way door except the §1 platform reality. **Active focus: §8, Stage A0 → A1.***
