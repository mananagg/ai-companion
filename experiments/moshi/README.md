# FD-2 — Moshi evaluation (isolated)

**Goal:** feel what true full-duplex S2S is like (Moshi listens & speaks
simultaneously, ~200ms latency, models interruptions/emotion in-model), and
assess it as MYRA's future **Talker**.

## Run
```bash
experiments/moshi/run.sh     # opens a web UI; talk with headphones
```
First run downloads ~4GB (moshiko q4). Quit with Ctrl-C.

## What to evaluate (fill in after listening)
- [ ] Voice naturalness vs Kokoro — is the duplex *feel* worth the switch?
- [ ] Latency / overlap — does she talk while you talk, backchannel?
- [ ] RAM/thermals on M4 16GB (close other apps; ~6-8GB while running)
- [ ] Steerability — can we shape persona? (Known limitation: Moshi is its
      own closed personality; no tool calling, no system prompt.)

## The architecture question this answers
Moshi as-is would REPLACE the brain (losing tools/memory/persona) — that's
why the blueprint says Thinker/Talker. Paths from here:
1. **PersonaPlex** (NVIDIA, Moshi-arch + persona/voice control) — research
   preprint; CUDA-first, no MLX port yet. Watch for weights/ports.
2. **Hybrid bridge (research):** Moshi's "inner monologue" text stream
   suggests a place to inject/steer from our Thinker. Nontrivial.
3. **Wait/train:** keep FD-1 pipeline; adopt an S2S Talker when a steerable
   open one lands (or fine-tune one — ties into the learning-loops plan).

## Env safety
Everything here lives in `.venv-moshi/`. The main project venv stays clean
(moshi's deps once broke it — hence this isolation policy).

## Verdict (Manan, July 2026 — live test)
- Full-duplex FEEL: excellent. Latency: loved it. **This is the target UX.**
- Responses: too short ("Yes, I do." / "Yes, I can."), doesn't act on asks,
  hallucinates heavily, closed personality — as predicted, unusable as the
  brain.
- Conclusion: **the duplex interaction model is validated; the model is not.**
  Direction: keep MYRA's Thinker; pursue a steerable Talker (PersonaPlex-
  style persona control, inner-monologue bridge, or fine-tuned S2S when
  open weights allow). The shutdown "leaked semaphore" warning is benign
  (multiprocessing cleanup noise).
