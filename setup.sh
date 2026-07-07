#!/bin/bash
# MYRA beta installer — one command from a fresh Mac (Apple Silicon).
#   ./setup.sh          install everything
#   ./setup.sh --models pre-download the AI models too (~8GB; otherwise
#                       they download on first run)
set -euo pipefail
cd "$(dirname "$0")"

say_step() { printf "\n\033[1;35m▸ %s\033[0m\n" "$1"; }

say_step "Checking prerequisites"
if [[ "$(uname -m)" != "arm64" ]]; then
  echo "MYRA needs Apple Silicon (M1+). Intel Macs are not supported."; exit 1
fi
PY=""
for cand in python3.12 python3.11 python3; do
  if command -v "$cand" >/dev/null 2>&1; then
    v=$("$cand" -c 'import sys; print(sys.version_info[:2] >= (3,11))')
    [[ "$v" == "True" ]] && PY="$cand" && break
  fi
done
if [[ -z "$PY" ]]; then
  echo "Python 3.11+ required. Install from python.org or 'brew install python@3.12'."; exit 1
fi
echo "  python: $PY ($($PY --version))"

say_step "Homebrew audio dependency (echo cancellation)"
if command -v brew >/dev/null 2>&1; then
  brew list speexdsp >/dev/null 2>&1 || brew install speexdsp
  brew list swig >/dev/null 2>&1 || brew install swig
else
  echo "  Homebrew not found — skipping. MYRA will run in half-duplex"
  echo "  (no echo cancellation). Install brew + rerun setup to enable."
fi

say_step "Python environment"
[[ -d .venv ]] || "$PY" -m venv .venv
./.venv/bin/pip install -q -U pip
if command -v brew >/dev/null 2>&1; then
  export CPPFLAGS="-I$(brew --prefix)/include" LDFLAGS="-L$(brew --prefix)/lib" ARCHFLAGS="-arch arm64"
fi
./.venv/bin/pip install -q -r requirements.txt || {
  echo "  (retrying without speexdsp — echo cancellation disabled)"
  grep -v "^speexdsp" requirements.txt > /tmp/req-noaec.txt
  ./.venv/bin/pip install -q -r /tmp/req-noaec.txt
}

say_step "Kokoro voice model (~305MB, one-time)"
mkdir -p ~/.ai-companion/models
[[ -f ~/.ai-companion/models/kokoro-v1.0.onnx ]] || curl -sL -o ~/.ai-companion/models/kokoro-v1.0.onnx \
  https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx
[[ -f ~/.ai-companion/models/voices-v1.0.bin ]] || curl -sL -o ~/.ai-companion/models/voices-v1.0.bin \
  https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin

if [[ "${1:-}" == "--models" ]]; then
  say_step "Pre-downloading brain + ears (~6GB, one-time)"
  ./.venv/bin/python - <<'PYEOF'
from mlx_lm import load
load("mlx-community/Qwen2.5-7B-Instruct-4bit")
import mlx_whisper, numpy as np
mlx_whisper.transcribe(np.zeros(8000, dtype=np.float32),
                       path_or_hf_repo="mlx-community/whisper-large-v3-turbo")
print("models cached")
PYEOF
fi

say_step "Sanity check"
./.venv/bin/python -c "from core.factory import DIALOGUE_REGISTRY; print('  core imports OK —', list(DIALOGUE_REGISTRY))"

cat <<'DONE'

✅ MYRA is installed.

  Talk to her:        .venv/bin/python run.py
  Interrupt her too:  .venv/bin/python run.py --duplex   (headphones best)
  With the ring UI:   .venv/bin/python run.py --ui       (see mac/README.md)
  Type instead:       .venv/bin/python run.py --text

First launch downloads the AI models if you skipped --models (a few GB).
Grant Microphone permission when macOS asks.

Give feedback by just telling her ("Myra, feedback: ...") — it's saved to
~/.ai-companion/feedback.md. Please send that file back to Manan. ♥
DONE
