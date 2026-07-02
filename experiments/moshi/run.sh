#!/bin/bash
# FD-2 experiment: talk to Moshi (Kyutai's full-duplex S2S model) locally.
# ISOLATED venv — never installs into the main project env.
# First run downloads ~4GB of weights (kyutai/moshiko-mlx-q4).
cd "$(dirname "$0")"
exec ./.venv-moshi/bin/python -m moshi_mlx.local_web -q 4
