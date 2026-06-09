# AI Companion — Stage A1 (voice loop)

A voice-first AI companion, *Her*-inspired. This is the **portable core** —
the platform-agnostic engine (dialogue · STT · LLM · TTS · memory). A thin
macOS shell (Swift) lands on top later; the same core becomes a Linux OS later.
See `AI-OS-Project-Blueprint.md` for the full plan and `CONTEXT.md` for how we
got here.

## What Stage A1 is
A concurrent streaming voice loop you can actually talk to: it transcribes you,
streams an LLM reply, and **starts speaking each sentence as soon as it's
generated** — then **stops instantly if you start talking** (barge-in). It is
deliberately built as a *swappable dialogue layer* so a true full-duplex
speech-to-speech model (PersonaPlex/Moshi-class) drops in later with no rewrite.

## Setup (Apple Silicon)
```bash
python -c "import platform; print(platform.processor())"   # expect 'arm'
conda create -n companion python=3.11 -y && conda activate companion
pip install -r requirements.txt
python run.py
```
First run downloads the STT + LLM models (a few GB).

## ⚠️ Use headphones
There's no acoustic echo cancellation yet. With open speakers, the mic hears
the AI's own voice and false-triggers barge-in. Headphones make A1 behave
correctly. Real AEC is a later task.

## How it works
```
mic ─▶ VAD/endpointing ─▶ STT ─▶ LLM (stream) ─▶ sentence buffer ─▶ TTS ─▶ speaker
                  ▲                                                   │
                  └──────────── barge-in (user speaks) ──────────────┘
```
Everything is config-driven (`config.yaml`) and selected via registries in
`core/factory.py`. No model names or logic are hardcoded in the engine code.

## Swap anything (the whole point)
- **STT:** `faster_whisper` → add `parakeet_mlx` for faster streaming
- **LLM:** `mlx` model string in `config.yaml` (hardware-adaptive in the product)
- **TTS:** `mac_say` (zero-dep) → `kokoro`/`piper` → `chatterbox`/`orpheus`
- **Dialogue:** `streaming_pipeline` → `full_duplex` (the frontier)
Add a class implementing the matching interface in `core/interfaces.py`, register
it in `core/factory.py`, point `config.yaml` at it. Done.

## The personality
Edit `persona.md` — that's the buddy's soul. Principle-driven, never canned.

## Tuning knobs (`config.yaml`)
- `vad_energy_threshold` — raise if it triggers on noise, lower if it misses you
- `silence_ms_to_end` — how long a pause ends your turn
- LLM `model` / `max_tokens` — latency vs. quality
- optimize **first-audio-out**, not total response time

## Status / next
A1 = this. Next: A1.5 better VAD (silero) + neural TTS (Kokoro) + AEC; then
A2 real memory + vector recall (encrypted); then A3 MCP actions. See blueprint.
