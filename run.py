#!/usr/bin/env python3
"""Stage A1 — voice loop entrypoint.  Run:  python run.py

First run downloads the STT + LLM models (a few GB), so it'll pause on startup.
Use headphones (see README — the open-mic + speakers combo will otherwise hear
its own voice and false-trigger barge-in until we add echo cancellation)."""
from core.config import Config
from core.factory import build_dialogue


def main():
    cfg = Config.load("config.yaml")
    print("loading models (first run downloads them)…")
    dialogue = build_dialogue(cfg)
    dialogue.run()


if __name__ == "__main__":
    main()
