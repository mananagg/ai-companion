"""Run MYRA as a background service, so the wake word means something.

The wake word is pointless if you have to start her from a terminal — at that
point she's already awake and listening, and the phrase is decoration. For
"Hey Myra" to be a real feature she has to be *already running, asleep*,
before you say it.

On macOS that's a LaunchAgent: launchd starts her at login, restarts her if
she crashes, and keeps her resident with no terminal open. She boots straight
into the asleep state, so she costs nothing and transcribes nothing until the
phrase is heard in your voice.

One honest caveat, and it's the thing most likely to bite: **microphone
access**. A launchd agent is not a GUI app, so macOS may not show the usual
permission prompt — it can simply deny and log an error. If she never wakes,
that is the first thing to check (see `--service-status`, which reports it).
The fix is to grant Microphone access to the process that runs her; the
long-term answer is the packaged .app, where TCC prompts behave normally.
"""
import os
import plistlib
import subprocess
import sys
from typing import Tuple

LABEL = "com.myra.companion"


def _paths() -> Tuple[str, str, str]:
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    plist = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")
    logs = os.path.expanduser("~/.ai-companion/logs")
    return repo, plist, logs


def _python(repo: str) -> str:
    venv = os.path.join(repo, ".venv", "bin", "python")
    return venv if os.path.exists(venv) else sys.executable


def _loaded() -> bool:
    r = subprocess.run(["launchctl", "list"], capture_output=True, text=True)
    return LABEL in (r.stdout or "")


def install() -> int:
    repo, plist_path, logs = _paths()
    os.makedirs(os.path.dirname(plist_path), exist_ok=True)
    os.makedirs(logs, exist_ok=True)

    cfg_path = os.path.join(repo, "config.yaml")
    try:
        from .config import Config
        if not Config.load(cfg_path).get("wake", "enabled", default=False):
            print("\n⚠  wake.enabled is false in config.yaml.\n"
                  "   As a background service she would listen and answer "
                  "everything she hears.\n"
                  "   Set wake.enabled: true first, then re-run this.\n")
            return 1
    except Exception as e:
        print(f"[ couldn't read config ({e}) — continuing ]")

    plist = {
        "Label": LABEL,
        # --ui exposes the local WebSocket bridge so the ring app can ATTACH
        # to this core. Without it the app would spawn a second MYRA and the
        # two would fight over the microphone.
        "ProgramArguments": [_python(repo), os.path.join(repo, "run.py"),
                             "--ui"],
        "WorkingDirectory": repo,
        "RunAtLoad": True,
        # Restart if she dies, but not in a tight loop if she's crash-looping.
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 10,
        "StandardOutPath": os.path.join(logs, "myra.log"),
        "StandardErrorPath": os.path.join(logs, "myra.err"),
        "ProcessType": "Interactive",     # don't get throttled like a batch job
        "EnvironmentVariables": {
            "PATH": "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": os.path.expanduser("~"),
        },
    }
    with open(plist_path, "wb") as f:
        plistlib.dump(plist, f)

    subprocess.run(["launchctl", "unload", plist_path],
                   capture_output=True)       # ignore "not loaded"
    r = subprocess.run(["launchctl", "load", "-w", plist_path],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(f"launchctl load failed: {(r.stderr or '').strip()}")
        return 1

    print(f"""
Installed. She now starts at login and stays resident, asleep.

  plist : {plist_path}
  logs  : {logs}/myra.log

Say "Hey Myra" — no terminal needed.

If she never answers, check the log first; the usual cause is microphone
permission, because a background agent doesn't always get the normal prompt:

  tail -f {logs}/myra.log

  .venv/bin/python run.py --service-status
""")
    return 0


def uninstall() -> int:
    _, plist_path, _ = _paths()
    subprocess.run(["launchctl", "unload", "-w", plist_path],
                   capture_output=True)
    if os.path.exists(plist_path):
        os.remove(plist_path)
    print("Removed. She no longer starts at login.")
    return 0


def status() -> int:
    repo, plist_path, logs = _paths()
    installed = os.path.exists(plist_path)
    loaded = _loaded()
    print(f"\nservice installed : {installed}  ({plist_path})")
    print(f"service loaded    : {loaded}")

    try:
        from .config import Config
        cfg = Config.load(os.path.join(repo, "config.yaml"))
        wake_on = cfg.get("wake", "enabled", default=False)
        phrase = cfg.get("wake", "phrase", default="hey myra")
        print(f"wake enabled      : {wake_on}   phrase: {phrase!r}")
        from .wake import VoiceProfile
        from .config import expand
        p = VoiceProfile(expand(cfg.get("wake", "profile_path",
                                        default="~/.ai-companion/voiceprint.json")))
        if p.enrolled():
            print(f"voiceprint        : {len(p.vectors)} samples, "
                  f"threshold {p.threshold}")
        else:
            print("voiceprint        : NOT ENROLLED — run: "
                  "python run.py --enroll")
    except Exception as e:
        print(f"config            : couldn't read ({e})")

    log = os.path.join(logs, "myra.log")
    err = os.path.join(logs, "myra.err")
    for path, label in ((log, "stdout"), (err, "stderr")):
        if os.path.exists(path) and os.path.getsize(path):
            tail = subprocess.run(["tail", "-n", "6", path],
                                  capture_output=True, text=True).stdout
            print(f"\nlast {label} ({path}):\n" +
                  "\n".join("  " + ln for ln in tail.splitlines()))
            # The failure mode people actually hit.
            if "microphone" in tail.lower() or "input device" in tail.lower() \
                    or "PortAudio" in tail:
                print("\n  ⚠ That looks like a microphone-permission problem. "
                      "Grant Microphone access to the app running her in\n"
                      "    System Settings → Privacy & Security → Microphone")
    print()
    return 0
