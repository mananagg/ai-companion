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
APP_NAME = "MYRA.app"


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


def _ui_plist_path() -> str:
    return os.path.expanduser(f"~/Library/LaunchAgents/{UI_LABEL}.plist")


def build_app_bundle() -> str:
    """Wrap the core in a real .app so macOS will grant it a microphone.

    The subtlety that cost us several rounds: it is not enough for the bundle
    to EXIST. TCC attributes a permission to the executable that is actually
    running, and our first attempt was a shell script that `exec`d the system
    Python — so the process asking for the mic was Python.framework, not
    MYRA. macOS duly showed a dialog about *Python*, MYRA never appeared in
    the Microphone list, and that list has no "+" to add it by hand.

    So the interpreter itself has to live inside the bundle. We copy Apple's
    framework `Python.app` (already a proper GUI-capable bundle), give it our
    identity and usage strings, and point it at run.py with PYTHONHOME /
    PYTHONPATH so it still sees the venv. Verified: arm64, and numpy,
    sounddevice, AppKit and mlx all import from the copy.
    """
    repo, _, _ = _paths()
    app = os.path.expanduser(f"~/Applications/{APP_NAME}")

    base = subprocess.run(
        [_python(repo), "-c", "import sys; print(sys.base_prefix)"],
        capture_output=True, text=True).stdout.strip()
    template = os.path.join(base, "Resources", "Python.app")
    if not os.path.isdir(template):
        print(f"[ service: no Python.app template at {template} — "
              "falling back to a script launcher (macOS may not prompt "
              "for the microphone) ]")
        template = ""

    if os.path.isdir(app):
        subprocess.run(["rm", "-rf", app], capture_output=True)
    os.makedirs(os.path.dirname(app), exist_ok=True)

    if template:
        subprocess.run(["cp", "-R", template, app], check=True)
        macos = os.path.join(app, "Contents", "MacOS")
        src = os.path.join(macos, "Python")
        exe = os.path.join(macos, "MYRA")
        if os.path.exists(src):
            os.rename(src, exe)         # the prompt shows the executable name
        exe_name = "MYRA"
    else:
        macos = os.path.join(app, "Contents", "MacOS")
        os.makedirs(macos, exist_ok=True)
        exe = os.path.join(macos, "myra")
        with open(exe, "w") as f:
            f.write("#!/bin/sh\n"
                    f'exec "{_python(repo)}" "{os.path.join(repo, "run.py")}"'
                    ' --ui "$@"\n')
        os.chmod(exe, 0o755)
        exe_name = "myra"

    info = {
        "CFBundleName": "MYRA",
        "CFBundleDisplayName": "MYRA",
        "CFBundleIdentifier": "com.myra.companion",
        "CFBundleExecutable": exe_name,
        "CFBundlePackageType": "APPL",
        "CFBundleVersion": "1.0",
        "CFBundleShortVersionString": "1.0",
        "LSUIElement": True,            # background companion, no Dock icon
        "NSMicrophoneUsageDescription":
            "MYRA listens for her wake word so you can talk to her hands-free.",
        "NSSpeechRecognitionUsageDescription":
            "MYRA transcribes your speech on this Mac to understand you.",
    }
    with open(os.path.join(app, "Contents", "Info.plist"), "wb") as f:
        plistlib.dump(info, f)

    # Copying and editing invalidates the template's signature, and an
    # unsigned bundle has no code identity for TCC to pin — so re-sign.
    signed = subprocess.run(
        ["codesign", "--force", "--deep", "--sign", "-", app],
        capture_output=True, text=True)
    if signed.returncode != 0:
        print(f"[ service: codesign FAILED — {signed.stderr.strip()[:160]} ]")
        print("[ service: without a signature macOS will not grant the mic. "
              f"Run:  codesign --force --deep --sign - {app} ]")
    return app


def _bundle_exec(app: str) -> str:
    macos = os.path.join(app, "Contents", "MacOS")
    for name in ("MYRA", "myra", "Python"):
        p = os.path.join(macos, name)
        if os.path.exists(p):
            return p
    return os.path.join(macos, "myra")


def _bundle_env(repo: str) -> dict:
    """PYTHONHOME/PYTHONPATH so the in-bundle interpreter finds the venv."""
    base = subprocess.run(
        [_python(repo), "-c", "import sys; print(sys.base_prefix)"],
        capture_output=True, text=True).stdout.strip()
    site = os.path.join(repo, ".venv", "lib", "python3.11", "site-packages")
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": os.path.expanduser("~"),
        "PYTHONHOME": base,
        "PYTHONPATH": repo + os.pathsep + site,
    }


def _domain() -> str:
    return f"gui/{os.getuid()}"


def stop() -> int:
    """Stop her, and have her STAY stopped.

    `pkill` cannot win this: launchd's KeepAlive exists precisely to restart
    her, so killing the process just proves the supervisor works. The only
    thing that actually stops a supervised service is telling the supervisor.
    """
    _, plist_path, _ = _paths()
    r = subprocess.run(["launchctl", "bootout", f"{_domain()}/{LABEL}"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        # Older macOS, or she wasn't loaded — unload is the fallback spelling.
        subprocess.run(["launchctl", "unload", "-w", plist_path],
                       capture_output=True)
    subprocess.run(["pkill", "-f", f"{APP_NAME}/Contents/MacOS"],
                   capture_output=True)
    print("Stopped. She won't come back until you run --start "
          "(or log in again, unless you also disable the agent).")
    return 0


def start() -> int:
    """Start her again after --stop."""
    _, plist_path, _ = _paths()
    if not os.path.exists(plist_path):
        print("Not installed yet — run:  python run.py --install-service")
        return 1
    r = subprocess.run(["launchctl", "bootstrap", _domain(), plist_path],
                       capture_output=True, text=True)
    if r.returncode != 0:
        subprocess.run(["launchctl", "load", "-w", plist_path],
                       capture_output=True)
    print("Started. Say \"Hey Myra\".")
    return 0


def restart() -> int:
    """Pick up code changes without reinstalling."""
    subprocess.run(["launchctl", "kickstart", "-k",
                    f"{_domain()}/{LABEL}"], capture_output=True)
    print("Restarted with the current code.")
    return 0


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
        # Run the interpreter that lives INSIDE the bundle, so TCC sees
        # MYRA asking for the microphone rather than Python.framework.
        "ProgramArguments": [_bundle_exec(app_path),
                             os.path.join(repo, "run.py"), "--ui"],
        "WorkingDirectory": repo,
        "RunAtLoad": True,
        # Restart if she dies, but not in a tight loop if she's crash-looping.
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 10,
        "StandardOutPath": os.path.join(logs, "myra.log"),
        "StandardErrorPath": os.path.join(logs, "myra.err"),
        "ProcessType": "Interactive",     # don't get throttled like a batch job
        "EnvironmentVariables": _bundle_env(repo),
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

    # Clear any agent left over from when the ring was a separate Swift app.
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
