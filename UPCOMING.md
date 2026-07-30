# Upcoming features

Ideas that aren't built yet, with an honest read on what each needs. Ordered
by what unlocks the most for the least. Updated as things land or die.

---

## 1. Screen tutor — "explain this to me" / "show me how to use this"

**The two use cases**

1. **Explain.** A video, a diagram, an equation is on screen. "Hey Myra, I'm
   not getting this." She looks at the screen, understands it, and explains
   in plain language — pointing at the specific thing she's talking about.
2. **Teach by doing.** Figma, a DAW, an unfamiliar app. "Show me how to make
   a simple track." She takes over, moves a visible cursor, clicks the real
   controls, and narrates each step.

These are the same machine with one difference: (1) is read-only, (2) acts.
Ship (1) first — it's genuinely useful alone, and it's where the hard part
(understanding the screen) gets solved.

### What already exists

More than you'd think:

| Piece | Where | State |
|---|---|---|
| Screen capture | `see_screen` in `core/macos_tools.py` | works, opt-in |
| Local vision model | `core/vision.py` (Qwen2-VL-2B, on-device) | works, lazy-loaded |
| Locate a thing on screen | `vision.locate()` → `point_screen` | works |
| On-screen pointer overlay | `mac/Companion/PointerOverlay.swift` | works |
| Clicking real UI | `app_click`, `app_type`, `app_key` (`core/control.py`) | works, needs Accessibility |
| Bounded takeover session | `ControlSession` — confirm, step budget, timeout | works |

So the skeleton is there. What's missing is **continuity**: today each of
those is a one-shot tool call. A tutor needs a *session* that watches, keeps
context across several turns, and can be interrupted.

### What's genuinely hard

- **Screenshots vs the accessibility tree.** A screenshot tells you what it
  *looks* like; the AX tree tells you what things *are* (button, slider, its
  label, its exact frame). Vision alone mis-clicks; AX alone can't read a
  video or a diagram. The 2026 state of the art on computer-use agents is to
  ground reasoning in spatial coordinates from the pixels, but for *clicking*
  the AX tree is far more reliable and far cheaper. **Use both: AX for
  actions, vision for understanding.**
- **A 2B local vision model is not enough** to explain a maths video. It can
  say "there is an equation" — not teach it. Explaining needs a frontier
  multimodal model, which means screen pixels leaving the machine. That is a
  real privacy decision, not a technical one, and it needs an explicit,
  visible consent step.
- **Video is not a screenshot.** Understanding a running explanation needs
  frames over time plus the audio. Start by pausing the video and reasoning
  about one frame + the surrounding transcript (YouTube captions are fetchable
  and cheap); real streaming comprehension is a much later problem.
- **Cost.** A frontier vision call per frame is the most expensive thing MYRA
  could do. Rate-limit it, capture on demand rather than continuously, and
  never poll.

### Step-by-step

**Phase 1 — Explain (read-only)**
1. `core/screen.py`: a `ScreenSession` that owns capture + a rolling short
   history, so follow-ups ("what about the part on the left?") keep context.
2. Add an AX-tree reader (`AXUIElement` via `osascript`/pyobjc) that returns
   window title, app, and labelled elements with frames. Cheap, exact, no
   pixels leave the machine.
3. Intent: "explain this / what am I looking at / I don't get this" → capture
   once, run the local vision model, answer. No cloud, no consent needed.
4. Escalation: if the local model's answer is thin, ask *out loud* — "I need
   to send a picture of your screen to do this properly, okay?" — and only on
   a spoken yes send one frame to the cloud model.
5. Reuse `PointerOverlay` so she points at what she's describing.
6. Redaction pass before any frame leaves: blur anything the AX tree marks as
   a secure text field, and refuse outright if a denied app (Keychain, 1Password,
   Messages) is frontmost.

**Phase 2 — Glass overlay**
7. A transparent always-on-top `NSPanel` covering the screen, click-through by
   default, showing a soft tint + her cursor so "she has taken over" is
   unmistakable. Escape key kills it instantly.
8. Draw primitives: point, circle a region, arrow, short caption. All driven
   from the existing bridge (`{"type":"point"}` already exists — extend it).

**Phase 3 — Teach by doing**
9. Extend `ControlSession` into a *tutor* mode: narrate → move the cursor →
   click → verify the screen changed → next step. Verification is the part
   that makes it not-a-demo: re-read the AX tree after each action and stop if
   it didn't change as expected.
10. Per-app knowledge is not hardcoded. She reads the AX tree to discover
    what exists, and the model plans against that — same rule as everywhere
    else in this codebase.
11. Hard limits reused from `core/security.py`: never type credentials, never
    click pay/checkout, stop on "stop", step budget, wall-clock timeout.

**Ordering rationale:** 1–5 is a shippable feature on its own and needs no new
permissions beyond Screen Recording. 6 must land before *any* cloud vision.
9–11 are the risky part and should wait until the explain path is trusted.

---

## 2. Proactivity — the daily-habit problem

Nothing here yet makes someone come back unprompted, which is the real
product risk (cost is now handled). An always-on companion can do what a chat
box structurally cannot: notice you've been at something three hours, surface
the thing you said you'd do, brief you before a call. Needs the wake gate
(done) and the job runtime (done) plus a scheduler and a *very* conservative
interruption policy — a companion that interrupts wrongly gets muted forever.

## 3. Self-improvement loops

See "Loops" below — a tester agent that drives MYRA, scores replies against
the battery's invariants, and produces preference data. Blocked on a working
cloud key.

## 4. Email via MCP

Provider-agnostic (Gmail/Outlook/IMAP) so the server holds the auth and MYRA
never sees a password. Reading is low-risk; sending sits behind the spoken
confirm gate.

## 5. Phone / remote

"Where's MYRA when I'm not at my Mac." Needs the core to be reachable
securely off-machine — currently bound to 127.0.0.1 on purpose.
