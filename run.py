#!/usr/bin/env python3
"""Voice-companion entrypoint.

  python run.py          # voice mode (mic + TTS)
  python run.py --enroll # record your wake-word voiceprint (do this first)
  python run.py --voices # show the current voice + what else is available
  python run.py --audition # hear each voice speak the same line, then choose
  python run.py --install-service   # run at login, asleep, so "Hey Myra" works
  python run.py --service-status    # is she running? why isn't she waking?
  python run.py --stop / --start / --restart   # pkill can't stop a service
  python run.py --selftest # run EVERY deterministic action for real
  python run.py --uninstall-service
  python run.py --text   # text harness: same brain, keyboard I/O — for
                         # debugging conversation/tool/memory behavior
                         # without the audio stack

First run downloads the STT + LLM models (a few GB), so it'll pause on
startup."""
import os as _os
# huggingface_hub warns on every boot that requests are
# unauthenticated. We only download public model weights, so the
# warning is noise in a voice console — silence it unless the user
# has actually set a token (then nothing is warned about anyway).
_os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
import warnings as _warnings
_warnings.filterwarnings(
    "ignore", message=r".*unauthenticated requests.*")
import logging as _logging
_logging.getLogger("huggingface_hub").setLevel(_logging.ERROR)
# The HF hub prints (not warns) "You are sending unauthenticated requests…"
# and per-file progress bars straight to stderr, so no warnings filter or
# logger level can silence them. Kill the progress bars via the documented
# env vars, and drop that one notice with a narrow stderr line filter — we
# only fetch PUBLIC weights, so a token buys nothing but the message is
# permanent noise in a voice console.
_os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
_os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")


class _QuietStderr:
    """Passes everything through except a couple of known-useless lines.
    Deliberately narrow: anything unrecognised still reaches you."""

    _DROP = ("unauthenticated requests to the HF Hub",
             "Fetching ", "Download complete", "Loading weights")

    def __init__(self, inner):
        self._inner = inner
        self._tripped = False

    def write(self, s):
        # Once anything error-shaped appears, stop filtering entirely for the
        # rest of the run. Tracebacks arrive as many small writes, so a
        # per-chunk check can drop a line in the middle of one.
        if self._tripped or "Traceback" in s or "Error" in s:
            self._tripped = True
            return self._inner.write(s)
        if any(k in s for k in self._DROP):
            return len(s)
        return self._inner.write(s)

    def __getattr__(self, name):
        return getattr(self._inner, name)


import sys as _sys
_sys.stderr = _QuietStderr(_sys.stderr)

import argparse
import os
import sys

from core.config import Config
from core.factory import build_dialogue


def _venv_hint(missing: str):
    """Running under the wrong interpreter is the #1 'it suddenly broke'.
    Diagnose it instead of dumping a traceback."""
    venv_py = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           ".venv", "bin", "python")
    in_venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    print(f"\nMissing package: {missing}")
    if not in_venv and os.path.exists(venv_py):
        print("You're using the system Python, not the project venv. Run:\n"
              "  source .venv/bin/activate && python run.py\n"
              "or simply:\n"
              "  .venv/bin/python run.py")
    else:
        print("Install dependencies with:\n  pip install -r requirements.txt")


def _parent_death_watchdog():
    """Exit when whatever launched us dies, so we never leak an orphan core
    holding the microphone. Polls the parent PID and exits once we've been
    reparented."""
    import threading, time

    def watch():
        ppid = os.getppid()
        while True:
            if os.getppid() != ppid:        # parent gone → we were orphaned
                os._exit(0)
            time.sleep(2)

    threading.Thread(target=watch, daemon=True).start()


def main():
    # NB: do NOT re-import Config here. It is already imported at module
    # level, and a function-local `from core.config import Config` would make
    # the name local to this whole function — so the `Config.load(args.config)`
    # further down raises UnboundLocalError on every normal startup. The
    # heavier imports below stay local because they pull in audio/model deps
    # that a plain run shouldn't pay for.
    if "--install-service" in sys.argv:
        from core.service import install
        return install()
    if "--uninstall-service" in sys.argv:
        from core.service import uninstall
        return uninstall()
    if "--stop" in sys.argv:
        from core.service import stop
        return stop()
    if "--start" in sys.argv:
        from core.service import start
        return start()
    if "--restart" in sys.argv:
        from core.service import restart
        return restart()
    if "--selftest" in sys.argv:
        from core.selftest import run as selftest
        return selftest(Config.load("config.yaml"))
    if "--service-status" in sys.argv:
        from core.service import status
        return status()
    if "--audition" in sys.argv:
        from core.engines import audition_voices
        extra = [a for a in sys.argv[2:] if not a.startswith("-")]
        return audition_voices(Config.load("config.yaml"),
                               " ".join(extra) or None)
    if "--voices" in sys.argv:
        from core.engines import list_voices
        return list_voices(Config.load("config.yaml"))
    if "--enroll" in sys.argv:
        from core.wake import enroll
        return 0 if enroll(Config.load("config.yaml")) else 1
    ap = argparse.ArgumentParser()
    ap.add_argument("--text", action="store_true",
                    help="text mode: same brain, no audio stack")
    ap.add_argument("--ui", action="store_true",
                    help="expose the WebSocket UI bridge for the Swift app")
    ap.add_argument("--duplex", action="store_true",
                    help="force full-duplex (now the config default)")
    ap.add_argument("--turn-based", action="store_true",
                    help="turn-based mode: mic muted while MYRA speaks "
                         "(use if barge-in is too twitchy on speakers)")
    ap.add_argument("--config", default="config.yaml")
    args = ap.parse_args()

    if args.ui:
        _parent_death_watchdog()

    cfg = Config.load(args.config)
    if args.text:
        cfg.set("dialogue", "engine", value="text_pipeline")
    if args.duplex:
        cfg.set("dialogue", "engine", value="full_duplex")
    if args.turn_based:
        cfg.set("dialogue", "engine", value="streaming_pipeline")
    if args.ui:
        cfg.set("ui", "enabled", value=True)

    print("loading models (first run downloads them)…")
    try:
        dialogue = build_dialogue(cfg)
    except ModuleNotFoundError as e:
        _venv_hint(e.name)
        sys.exit(1)
    dialogue.run()


def _log_exit(fn):
    """Never let her die silently.

    Under launchd she was restarting in a loop with NOTHING in either log —
    no traceback, no crash report. A silent exit is the worst failure mode
    there is: it looks identical to "she isn't listening", and you cannot
    debug what you cannot see. Anything that ends this process now says so.
    """
    import traceback
    try:
        rc = fn()
        print(f"[ exit: run() returned {rc!r} ]", flush=True)
        return rc
    except KeyboardInterrupt:
        print("[ exit: interrupted ]", flush=True)
        return 0
    except SystemExit as e:
        print(f"[ exit: SystemExit({e.code!r}) ]", flush=True)
        raise
    except BaseException as e:
        print(f"[ exit: {type(e).__name__}: {e} ]", flush=True)
        traceback.print_exc()
        raise


if __name__ == "__main__":
    _log_exit(main)
