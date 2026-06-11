#!/usr/bin/env python3
"""Voice-companion entrypoint.

  python run.py          # voice mode (mic + TTS)
  python run.py --text   # text harness: same brain, keyboard I/O — for
                         # debugging conversation/tool/memory behavior
                         # without the audio stack

First run downloads the STT + LLM models (a few GB), so it'll pause on
startup."""
import argparse

from core.config import Config
from core.factory import build_dialogue


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--text", action="store_true",
                    help="text mode: same brain, no audio stack")
    ap.add_argument("--config", default="config.yaml")
    args = ap.parse_args()

    cfg = Config.load(args.config)
    if args.text:
        cfg.set("dialogue", "engine", value="text_pipeline")

    print("loading models (first run downloads them)…")
    dialogue = build_dialogue(cfg)
    dialogue.run()


if __name__ == "__main__":
    main()
