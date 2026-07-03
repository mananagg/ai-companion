# Context-driven prosody — evaluation (July 2026)

Goal: question intonation / tone-by-context ("Still there?" should SOUND like
a question). Candidates + measured reality on M4 16GB:

| Model | Context prosody | Apple Silicon | Measured RTF (M4) | Verdict |
|---|---|---|---|---|
| Sesame CSM-1B (8-bit, mlx-audio) | ★ best-in-class (conditions on convo) | MLX port | **4.24** | too slow live |
| Chatterbox | good (exaggeration ctl) | MPS | **2.4–3.0** | too slow live |
| Orpheus 3B | good (emotion tags) | no native (CUDA/vLLM) | — | not viable |
| Dia 1.6B | good (dialogue) | CUDA required | — | not viable |
| Kokoro 82M (current) | none (flat) | ✓ | **~0.15** | fast, no prosody |

Conclusion: on this hardware, real-time + contextual prosody is not yet
achievable with open local models. Paths:
1. **Cloud Talker option** (ElevenLabs / Cartesia stream <200ms — what
   Clicky uses). Config-swappable engine, honest disclosure; conversation
   TEXT stays local, only the reply text goes out for synthesis.
2. Better hardware (M-Ultra / GPU box) → CSM-1B becomes viable.
3. Train/distill a small expressive voice (ties into learning-loops plan).

Note: sesame/csm-1b default voice prompt is HF-gated; we used our own
Kokoro-generated reference (myra_ref.wav) — cloning worked fine.
