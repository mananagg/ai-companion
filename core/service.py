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
UI_LABEL = "com.myra.ring"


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


def find_ui_app() -> str:
    """Locate the built ring app.

    The core running headless is only half of "she's on" — with no window
    there is nothing to look at, which is exactly why the ring never appeared
    even though the service was healthy and the bridge was open.
    """
    import glob
    candidates = [
        "/Applications/Companion.app",
        os.path.expanduser("~/Applications/Companion.app"),
    ]
    candidates += sorted(glob.glob(os.path.expanduser(
        "~/Library/Developer/Xcode/DerivedData/Companion-*/Build/Products/"
        "*/Companion.app")), reverse=True)
    for c in candidates:
        if os.path.isdir(c):
            return c
    return ""


def _ui_plist_path() -> str:
    return os.path.expanduser(f"~/Library/LaunchAgents/{UI_LABEL}.plist")


def install_ui() -> bool:
    """Start the ring at login too, and keep it alive.

    Points at the binary inside the bundle rather than `open -a`: `open`
    exits immediately, so launchd would think the job finished and (with
    KeepAlive) relaunch it forever.
    """
    app = find_ui_app()
    if not app:
        print("\n⚠  No built Companion.app found, so there's no ring to show.\n"
              "   Build it once in Xcode (mac/README.md), then re-run this.\n"
              "   The core still works headless — you just can't see her.\n")
        return False
    binary = os.path.join(app, "Contents", "MacOS", "Companion")
    if not os.path.exists(binary):
        print(f"[ ring: {app} has no executable inside — rebuild it ]")
        return False
    plist = {
        "Label": UI_LABEL,
        "ProgramArguments": [binary],
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 10,
    }
    path = _ui_plist_path()
    with open(path, "wb") as f:
        plistlib.dump(plist, f)
    subprocess.run(["launchctl", "unload", path], capture_output=True)
    r = subprocess.run(["launchctl", "load", "-w", path],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(f"[ ring: launchctl load failed: {(r.stderr or '').strip()} ]")
        return False
    print(f"  ring  : {app}")
    return True


APP_NAME = "MYRA.app"


def build_app_bundle() -> str:
    """Wrap the core in a minimal .app so macOS will grant it a microphone.

    This is the fix for the failure that made the whole feature useless: a
    bare launchd agent running `python` is not an application, so TCC has
    nothing to attribute a permission to. It doesn't prompt and it doesn't
    error — the mic simply returns silence forever, which looks exactly like
    "she isn't listening". Verified: the foreground process transcribed
    speech while the service heard nothing at all.

    A bundle with its own identifier and usage description gives TCC
    something to ask about, and the answer sticks.
    """
    repo, _, _ = _paths()
    app = os.path.expanduser(f"~/Applications/{APP_NAME}")
    macos = os.path.join(app, "Contents", "MacOS")
    os.makedirs(macos, exist_ok=True)

    launcher = os.path.join(macos, "myra")
    with open(launcher, "w") as f:
        f.write("#!/bin/sh\n"
                f'exec "{_python(repo)}" "{os.path.join(repo, "run.py")}" '
                '--ui "$@"\n')
    os.chmod(launcher, 0o755)

    info = {
        "CFBundleName": "MYRA",
        "CFBundleDisplayName": "MYRA",
        "CFBundleIdentifier": "com.myra.companion",
        "CFBundleExecutable": "myra",
        "CFBundlePackageType": "APPL",
        "CFBundleVersion": "1.0",
        "CFBundleShortVersionString": "1.0",
        # No Dock icon — she's a background companion, not a window.
        "LSUIElement": True,
        # These strings are what macOS shows in the permission prompt.
        "NSMicrophoneUsageDescription":
            "MYRA listens for her wake word so you can talk to her hands-free.",
        "NSSpeechRecognitionUsageDescription":
            "MYRA transcribes your speech on this Mac to understand you.",
    }
    with open(os.path.join(app, "Contents", "Info.plist"), "wb") as f:
        plistlib.dump(info, f)
    return app


def _remove_legacy_ui_agent():
    """Unload the old Swift-app LaunchAgent if it's still installed.

    It's the thing that left a ring on screen after MYRA was gone and spawned
    a second core. Removing it here means upgrading doesn't leave a ghost.
    """
    path = _ui_plist_path()
    subprocess.run(["launchctl", "unload", "-w", path], capture_output=True)
    if os.path.exists(path):
        os.remove(path)
        print("[ removed the old separate ring agent — the core draws its "
              "own now ]")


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

    app_path = build_app_bundle()
    plist = {
        "Label": LABEL,
        # --ui exposes the local WebSocket bridge so the ring app can ATTACH
        # to this core. Without it the app would spawn a second MYRA and the
        # two would fight over the microphone.
        "ProgramArguments": [os.path.join(app_path, "Contents", "MacOS",
                                          "myra")],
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

    # No separate ring agent any more — the core draws its own ring, so it
    # starts and stops with her. install_ui() is kept only to REMOVE a stale
    # agent from the old Swift-app setup.
    _remove_legacy_ui_agent()
    print(f"""
Installed. She now starts at login and stays resident, asleep.

  app   : {app_path}
  plist : {plist_path}
  logs  : {logs}/myra.log

Say "Hey Myra" — no terminal needed.
The ring shows presence: dim = asleep, bright = awake. It is drawn by the
core itself, so it disappears when she does.

If she never answers, check the log first; the usual cause is microphone
permission, because a background agent doesn't always get the normal prompt:

  tail -f {logs}/myra.log

  .venv/bin/python run.py --service-status
""")
    return 0


def uninstall() -> int:
    _, plist_path, _ = _paths()
    for path in (plist_path, _ui_plist_path()):
        subprocess.run(["launchctl", "unload", "-w", path], capture_output=True)
        if os.path.exists(path):
            os.remove(path)
    print("Removed. She no longer starts at login.")
    return 0


def _mic_report(logs: str) -> str:
    """Is the running service actually receiving audio?

    A denied microphone under launchd produces no error and no prompt — just
    permanent silence, which is indistinguishable from "nobody is talking".
    The log tells us: if she has captured ANY utterance she is hearing fine.
    """
    log = os.path.join(logs, "myra.log")
    if not os.path.exists(log):
        return "unknown (no log yet)"
    try:
        with open(log, errors="ignore") as f:
            body = f.read()
    except Exception:
        return "unknown (couldn't read the log)"
    if "[ heard" in body:
        return "receiving audio"
    if "[ turn: listening" in body:
        return ("NO AUDIO CAPTURED YET. If you've spoken near it, macOS is "
                "denying the mic:\n"
                "                    System Settings > Privacy & Security > "
                "Microphone > enable MYRA")
    return "not started listening yet"


def status() -> int:
    repo, plist_path, logs = _paths()
    installed = os.path.exists(plist_path)
    loaded = _loaded()
    print(f"\nservice installed : {installed}  ({plist_path})")
    print(f"service loaded    : {loaded}")
    app = find_ui_app()
    ui_loaded = UI_LABEL in (subprocess.run(["launchctl", "list"],
                             capture_output=True, text=True).stdout or "")
    print(f"ring app          : {app or 'NOT BUILT — see mac/README.md'}")
    print(f"ring running      : {ui_loaded}")
    import socket
    s = socket.socket()
    s.settimeout(1.0)
    bridge_up = s.connect_ex(("127.0.0.1", 8765)) == 0
    s.close()
    print("bridge (port 8765): " + ("open" if bridge_up else
          "CLOSED — the ring has nothing to attach to"))
    print("microphone        : " + _mic_report(logs))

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
