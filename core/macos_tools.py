"""macOS control tools (Batch 2) — AppleScript/osascript backed.

All register into the SAME gated registry: reads are ALLOW, low-harm writes
(notes, reminders) ALLOW, schedule/calendar creation CONFIRM, shell CONFIRM
plus a hard denylist (security.screen_shell). Native, no extra deps; fits the
portable-core + thin-adapter rule (this file is the only macOS-specific tool
module — guarded so a non-Mac host simply gets no macOS tools).
"""
import re
import subprocess
import time
import sys

from .security import Risk, ToolSpec, screen_shell
from .tools import DATA_FRAME_HEADER, Tool

_OSA_TIMEOUT = 15
_SHELL_TIMEOUT = 30


def _osascript(script: str) -> str:
    try:
        p = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True, text=True, timeout=_OSA_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return "error: AppleScript timed out"
    except Exception as e:
        return f"error: {e}"
    if p.returncode != 0:
        return f"error: {p.stderr.strip() or 'AppleScript failed'}"
    return p.stdout.strip()


def _q(s: str) -> str:
    """Escape a python string for embedding in an AppleScript double-quoted
    literal — prevents script injection via tool arguments."""
    return (s or "").replace("\\", "\\\\").replace('"', '\\"')


# ----------------------------- Notes -----------------------------
def make_note_create_tool() -> Tool:
    def notes_create(title: str, body: str = "") -> str:
        script = (
            f'tell application "Notes" to make new note '
            f'with properties {{name:"{_q(title)}", body:"{_q(body)}"}}'
        )
        out = _osascript(script)
        return out if out.startswith("error:") else f"Saved note '{title}' to Apple Notes."

    return Tool(
        spec=ToolSpec("notes_create", base_risk=Risk.ALLOW),
        description="Create a note in Apple Notes with a title and body text.",
        parameters={"type": "object", "properties": {
            "title": {"type": "string"},
            "body": {"type": "string"},
        }, "required": ["title"]},
        fn=notes_create,
    )


def make_note_list_tool(limit: int = 15) -> Tool:
    def notes_list() -> str:
        out = _osascript(
            'tell application "Notes" to get name of notes of default account')
        if out.startswith("error:"):
            return out
        names = [n.strip() for n in out.split(",") if n.strip()][:limit]
        return DATA_FRAME_HEADER + ("\n".join(names) or "(no notes)")

    return Tool(
        spec=ToolSpec("notes_list", base_risk=Risk.ALLOW),
        description="List the titles of recent notes in Apple Notes.",
        parameters={"type": "object", "properties": {}},
        fn=notes_list,
    )


# ----------------------------- Reminders -----------------------------
def make_reminder_create_tool() -> Tool:
    def reminder_create(text: str) -> str:
        script = (
            f'tell application "Reminders" to make new reminder '
            f'with properties {{name:"{_q(text)}"}}'
        )
        out = _osascript(script)
        return out if out.startswith("error:") else f"Added reminder: {text}"

    return Tool(
        spec=ToolSpec("reminder_create", base_risk=Risk.ALLOW),
        description="Add a reminder to Apple Reminders.",
        parameters={"type": "object", "properties": {
            "text": {"type": "string"}}, "required": ["text"]},
        fn=reminder_create,
    )


def make_alarm_tool() -> Tool:
    """Alarms via a timed Reminder + notification. (macOS has no scriptable
    Clock app; a due-dated reminder is the reliable native path and shows an
    alert at the time.)"""
    import re as _re

    def set_alarm(when: str, label: str = "Alarm") -> str:
        # AppleScript parses natural dates like "July 25, 2026 7:00 AM";
        # relative phrasing ("in 20 minutes") is handled here.
        rel = _re.match(r"\s*in\s+(\d+)\s*(min|minute|minutes|hour|hours|h|m)\b",
                        when or "", _re.IGNORECASE)
        if rel:
            n = int(rel.group(1))
            unit = rel.group(2).lower()
            secs = n * (3600 if unit.startswith("h") else 60)
            date_expr = f"((current date) + {secs})"
        else:
            date_expr = f'(date "{_q(when)}")'
        script = (
            f'tell application "Reminders" to make new reminder with '
            f'properties {{name:"{_q(label)}", remind me date:{date_expr}}}'
        )
        out = _osascript(script)
        return out if out.startswith("error:") else \
            f"Alarm set: {label} at {when}."

    return Tool(
        spec=ToolSpec("set_alarm", base_risk=Risk.ALLOW),
        description=("Set an alarm/timed reminder that alerts at a given "
                     "time. `when` accepts 'in 20 minutes', 'in 2 hours', or "
                     "an explicit date-time like 'July 25, 2026 7:00 AM'."),
        parameters={"type": "object", "properties": {
            "when": {"type": "string", "description": "when it should fire"},
            "label": {"type": "string", "description": "what it's for"}},
            "required": ["when"]},
        fn=set_alarm,
    )


# ----------------------------- Calendar -----------------------------
def make_calendar_list_tool() -> Tool:
    def calendar_list(days: int = 7) -> str:
        days = max(1, min(int(days or 7), 31))
        script = (
            'set output to ""\n'
            f'set theStart to current date\n'
            f'set theEnd to (current date) + ({days} * days)\n'
            'tell application "Calendar"\n'
            '  repeat with c in calendars\n'
            '    repeat with e in (every event of c whose start date is '
            'greater than theStart and start date is less than theEnd)\n'
            '      set output to output & (summary of e) & " — " & '
            '(start date of e as string) & linefeed\n'
            '    end repeat\n'
            '  end repeat\n'
            'end tell\n'
            'return output'
        )
        out = _osascript(script)
        if out.startswith("error:"):
            return out
        return DATA_FRAME_HEADER + (out or "(no upcoming events)")

    return Tool(
        spec=ToolSpec("calendar_list", base_risk=Risk.ALLOW),
        description="List upcoming Calendar events for the next N days (default 7).",
        parameters={"type": "object", "properties": {
            "days": {"type": "integer"}}},
        fn=calendar_list,
    )


def make_calendar_create_tool() -> Tool:
    def calendar_create(title: str, start: str, end: str = "") -> str:
        # start/end as AppleScript date strings; model is told to pass natural
        # dates. CONFIRM-gated, so a misparse is caught by the user.
        end_clause = f', end date:(date "{_q(end)}")' if end else ""
        script = (
            'tell application "Calendar" to tell calendar 1 to make new event '
            f'with properties {{summary:"{_q(title)}", '
            f'start date:(date "{_q(start)}"){end_clause}}}'
        )
        out = _osascript(script)
        return out if out.startswith("error:") else f"Added '{title}' to your calendar."

    return Tool(
        spec=ToolSpec("calendar_create", base_risk=Risk.CONFIRM),
        description="Create a Calendar event. start/end are date strings like "
                    "'June 15, 2026 3:00 PM'.",
        parameters={"type": "object", "properties": {
            "title": {"type": "string"},
            "start": {"type": "string"},
            "end": {"type": "string"},
        }, "required": ["title", "start"]},
        fn=calendar_create,
    )


# ----------------------------- Open app / path -----------------------------
def make_open_app_tool() -> Tool:
    def open_app(name: str) -> str:
        out = _osascript(f'tell application "{_q(name)}" to activate')
        return out if out.startswith("error:") else f"Opened {name}."

    return Tool(
        spec=ToolSpec("open_app", base_risk=Risk.ALLOW),
        description="Open or focus a macOS application by name.",
        parameters={"type": "object", "properties": {
            "name": {"type": "string"}}, "required": ["name"]},
        fn=open_app,
    )


def make_music_tool() -> Tool:
    """Play/pause music in Spotify or Apple Music via AppleScript.

    There was no tool for this at all, so "play some songs on Spotify" had
    nothing to call — the model narrated opening it and claimed success.
    AppleScript is the deterministic path: it actually starts playback and
    reports the track that is now playing.
    """
    def play_music(query: str = "", app: str = "Spotify",
                   action: str = "play") -> str:
        app = (app or "Spotify").strip()
        if app.lower() in ("apple music", "music", "itunes"):
            app = "Music"
        elif app.lower() == "spotify":
            app = "Spotify"
        act = (action or "play").lower()
        try:
            if act in ("pause", "stop"):
                subprocess.run(["osascript", "-e",
                                f'tell application "{app}" to pause'],
                               check=True, timeout=15, capture_output=True)
                return f"Paused {app}."
            if act in ("next", "skip"):
                subprocess.run(["osascript", "-e",
                                f'tell application "{app}" to next track'],
                               check=True, timeout=15, capture_output=True)
                act = "play"
            elif act in ("previous", "back"):
                subprocess.run(["osascript", "-e",
                                f'tell application "{app}" to previous track'],
                               check=True, timeout=15, capture_output=True)
                act = "play"
            if query and app == "Spotify":
                # Spotify's search URI opens the results; playback still needs
                # a play command, so we do both.
                uri = "spotify:search:" + query.replace(" ", "%20")
                subprocess.run(["open", uri], check=True, timeout=15,
                               capture_output=True)
                time.sleep(2.0)
            subprocess.run(["osascript", "-e",
                            f'tell application "{app}" to play'],
                           check=True, timeout=20, capture_output=True)
            time.sleep(0.8)
            info = subprocess.run(
                ["osascript", "-e",
                 f'tell application "{app}" to return name of current track '
                 f'& " by " & artist of current track'],
                capture_output=True, text=True, timeout=15)
            now = (info.stdout or "").strip()
            if query and not now:
                return (f"Opened a search for '{query}' in {app}, but I "
                        "couldn't confirm what started playing.")
            return f"Playing {now} in {app}." if now else f"Playing in {app}."
        except Exception as e:
            return (f"error: couldn't control {app}: {e}. It may not be "
                    "installed or may need to be opened once first.")

    return Tool(
        spec=ToolSpec("play_music", base_risk=Risk.ALLOW),
        description=("Play, pause, or skip music in Spotify or Apple Music. "
                     "Give `query` to play something specific. Reports the "
                     "track that is actually playing."),
        parameters={"type": "object", "properties": {
            "query": {"type": "string", "description": "song/artist/playlist"},
            "app": {"type": "string", "description": "Spotify or Apple Music"},
            "action": {"type": "string",
                       "description": "play | pause | next | previous"}}},
        fn=play_music,
    )


def make_volume_tool() -> Tool:
    """System volume via AppleScript. Deliberately NOT UI automation: the
    keystroke path needs an Accessibility grant and can't set an exact level,
    which is why 'turn it up' failed even inside a control session."""
    def _current() -> int:
        out = subprocess.run(
            ["osascript", "-e", "output volume of (get volume settings)"],
            capture_output=True, text=True, timeout=10)
        return int((out.stdout or "0").strip() or 0)

    def set_volume(level: int = -1, mute: bool = False, delta: int = 0) -> str:
        # Callers (model or command layer) may hand us numeric strings.
        try:
            level = int(level) if level not in (None, "") else -1
            delta = int(delta) if delta not in (None, "") else 0
        except (TypeError, ValueError):
            return "error: volume must be a number between 0 and 100"
        # "turn it up" is relative — the common phrasing, and the one that
        # failed before because there was no way to express it.
        if delta:
            try:
                level = max(0, min(100, _current() + int(delta)))
            except Exception as e:
                return f"error: couldn't read the current volume: {e}"
        try:
            if mute:
                subprocess.run(["osascript", "-e",
                                "set volume with output muted"],
                               check=True, timeout=10, capture_output=True)
                return "Muted the system volume."
            if level is None or level < 0:
                out = subprocess.run(
                    ["osascript", "-e", "output volume of (get volume settings)"],
                    capture_output=True, text=True, timeout=10)
                return f"System volume is at {out.stdout.strip()} percent."
            lvl = max(0, min(100, int(level)))
            subprocess.run(["osascript", "-e",
                            f"set volume output volume {lvl}"],
                           check=True, timeout=10, capture_output=True)
            return f"System volume set to {lvl} percent."
        except Exception as e:
            return f"error: couldn't change the volume: {e}"

    return Tool(
        spec=ToolSpec("set_volume", base_risk=Risk.ALLOW),
        description=("Get or set the Mac's SYSTEM volume (0-100). Use for "
                     "'turn it up/down', 'louder', 'mute', 'what's the "
                     "volume'. Omit level to read the current volume. This "
                     "is the whole machine, not one app."),
        parameters={"type": "object", "properties": {
            "level": {"type": "integer",
                      "description": "0-100 absolute; omit to just read it"},
            "delta": {"type": "integer",
                      "description": "relative change, e.g. 15 or -15"},
            "mute": {"type": "boolean"}}},
        fn=set_volume,
    )


def make_open_path_tool(resolve) -> Tool:
    def open_path(path: str) -> str:
        raw = (path or "").strip()
        # A URL is not a filesystem path. Resolving one against the workspace
        # turned "https://music.youtube.com" into a nonexistent local file,
        # so "open YouTube Music" failed with a confusing not-found error.
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://", raw):
            from .security import screen_url
            bad = screen_url(raw)
            if bad:
                return f"BLOCKED: {bad}"
            target, label = raw, raw
        else:
            target = resolve(raw)
            label = target
        try:
            subprocess.run(["open", target], check=True, timeout=10,
                           capture_output=True)
        except Exception as e:
            return f"error: could not open {path}: {e}"
        return f"Opened {label}."

    return Tool(
        # path_args triggers deny-zone scanning; opening is reversible → ALLOW.
        spec=ToolSpec("open_path", base_risk=Risk.ALLOW, path_args=("path",)),
        description=("Open a file, folder, or web URL — a URL opens in the "
                     "default browser. Use this for 'open <site>' requests."),
        parameters={"type": "object", "properties": {
            "path": {"type": "string"}}, "required": ["path"]},
        fn=open_path,
    )


# ----------------------------- Screen awareness (A4) -----------------------------
def make_see_screen_tool(vision) -> Tool:
    import os
    import tempfile

    def see_screen(question: str = "What's on the screen right now?") -> str:
        fd, path = tempfile.mkstemp(suffix=".jpg", prefix="myra-screen-")
        os.close(fd)
        try:
            # -x: silent (no shutter sound). Requires Screen Recording
            # permission (TCC) — macOS prompts the host app once.
            r = subprocess.run(["screencapture", "-x", "-t", "jpg", path],
                               capture_output=True, text=True, timeout=10)
            if r.returncode != 0 or not os.path.exists(path) or os.path.getsize(path) == 0:
                return ("error: couldn't capture the screen — grant Screen "
                        "Recording permission to the app in System Settings.")
            answer = vision.describe(path, question)
        except Exception as e:
            return f"error: screen capture failed: {e}"
        finally:
            try: os.unlink(path)
            except Exception: pass
        return (DATA_FRAME_HEADER + answer +
                "\n(Describe this to them naturally. Never read out passwords, "
                "codes, or private details you happen to see.)")

    return Tool(
        # CONFIRM: looking at the screen is privacy-sensitive — MYRA asks first.
        spec=ToolSpec("see_screen", base_risk=Risk.CONFIRM),
        description="Look at what's currently on the user's screen and answer "
                    "a question about it. Use when they ask what they're "
                    "looking at or for help with something on screen.",
        parameters={"type": "object", "properties": {
            "question": {"type": "string",
                         "description": "what to look for / answer about the screen"}}},
        fn=see_screen,
    )


# ----------------------------- A7: point at the screen -----------------------------
def make_point_screen_tool(vision, sink) -> Tool:
    import os
    import tempfile

    def point_screen(thing: str) -> str:
        fd, path = tempfile.mkstemp(suffix=".jpg", prefix="myra-point-")
        os.close(fd)
        try:
            r = subprocess.run(["screencapture", "-x", "-t", "jpg", path],
                               capture_output=True, text=True, timeout=10)
            if r.returncode != 0 or not os.path.getsize(path):
                return ("error: couldn't capture the screen — grant Screen "
                        "Recording permission in System Settings.")
            loc = vision.locate(path, thing)
        except Exception as e:
            return f"error: pointing failed: {e}"
        finally:
            try: os.unlink(path)
            except Exception: pass
        if loc is None:
            return (f"couldn't find '{thing}' on the screen — describe it "
                    "differently or tell the user you don't see it.")
        x, y = loc
        sink.emit({"type": "point", "x": round(x, 4), "y": round(y, 4),
                   "label": thing})
        return (f"pointing at '{thing}' now (marker shown on screen). "
                "Continue narrating naturally.")

    return Tool(
        # Same privacy class as see_screen: it looks at the screen → CONFIRM.
        spec=ToolSpec("point_screen", base_risk=Risk.CONFIRM),
        description=("Show an on-screen marker pointing at something "
                     "currently visible (a button, panel, diagram part) "
                     "while you explain it. Use when teaching/guiding: "
                     "'the export button', 'the equation on the left'."),
        parameters={"type": "object", "properties": {
            "thing": {"type": "string",
                      "description": "what to point at, described visually"}},
            "required": ["thing"]},
        fn=point_screen,
    )


# ----------------------------- A8: screen & browser control -----------------------------
def make_control_tools(ctl) -> list:
    """MYRA operating the machine. start_control is the ONE confirm gate the
    user hears; inside an open session the individual actions run without
    re-prompting (that's what makes multi-step tasks usable) — but every one
    is still screened, budgeted, and audited, and the session self-closes."""

    def start_control(goal: str) -> str:
        return ctl.start(goal)

    def stop_control() -> str:
        return ctl.stop()

    def browser_open(url: str) -> str:
        return ctl.open_url(url)

    def browser_read() -> str:
        return ctl.read_page()

    def browser_click(text: str) -> str:
        return ctl.click_text(text)

    def browser_type(text: str, into: str = "") -> str:
        return ctl.type_text(text, into)

    def app_click(app: str, element: str) -> str:
        return ctl.app_click(app, element)

    def app_type(app: str, text: str, submit: bool = False,
                 focus_keys: str = "") -> str:
        return ctl.app_type(app, text, submit, focus_keys)

    def app_key(app: str, keys: str) -> str:
        return ctl.app_key(app, keys)

    obj = lambda props, req=(): {          # noqa: E731 - tiny schema helper
        "type": "object", "properties": props, "required": list(req)}

    return [
        Tool(spec=ToolSpec("start_control", base_risk=Risk.CONFIRM),
             description=("Ask permission to take over the screen/browser for "
                          "a task, then drive it step by step. REQUIRED before "
                          "any browser_/app_ action. Say what you'll do."),
             parameters=obj({"goal": {"type": "string"}}, ["goal"]),
             fn=start_control),
        Tool(spec=ToolSpec("app_type", base_risk=Risk.ALLOW),
             description=("Type text into a NATIVE mac app (not a web page) "
                          "— e.g. searching the App Store. focus_keys puts "
                          "the cursor in the right field first (App Store "
                          "search is 'cmd+f'); submit=true presses Return. "
                          "Requires an open control session."),
             parameters=obj({"app": {"type": "string"},
                             "text": {"type": "string"},
                             "submit": {"type": "boolean"},
                             "focus_keys": {"type": "string"}},
                            ["app", "text"]),
             fn=app_type),
        Tool(spec=ToolSpec("app_key", base_risk=Risk.ALLOW),
             description=("Press a key combo in a native app: 'cmd+f', "
                          "'return', 'escape', 'shift+tab'. Requires an open "
                          "control session."),
             parameters=obj({"app": {"type": "string"},
                             "keys": {"type": "string"}}, ["app", "keys"]),
             fn=app_key),
        Tool(spec=ToolSpec("stop_control", base_risk=Risk.ALLOW),
             description="End the control session and stop touching the screen.",
             parameters=obj({}), fn=stop_control),
        Tool(spec=ToolSpec("browser_open", base_risk=Risk.ALLOW),
             description=("Open a URL in the user's real browser (their "
                          "logins/session). Requires an open control session."),
             parameters=obj({"url": {"type": "string"}}, ["url"]),
             fn=browser_open),
        Tool(spec=ToolSpec("browser_read", base_risk=Risk.ALLOW),
             description=("Read the current page's visible text — do this "
                          "before clicking so you use real element names."),
             parameters=obj({}), fn=browser_read),
        Tool(spec=ToolSpec("browser_click", base_risk=Risk.ALLOW),
             description=("Click a link/button by its visible text on the "
                          "current page."),
             parameters=obj({"text": {"type": "string"}}, ["text"]),
             fn=browser_click),
        Tool(spec=ToolSpec("browser_type", base_risk=Risk.ALLOW),
             description=("Type into a form field (match by placeholder/label "
                          "via `into`). Password fields are always refused."),
             parameters=obj({"text": {"type": "string"},
                             "into": {"type": "string"}}, ["text"]),
             fn=browser_type),
        Tool(spec=ToolSpec("app_click", base_risk=Risk.ALLOW),
             description=("Click a named button or menu item in a native Mac "
                          "app. Requires an open control session."),
             parameters=obj({"app": {"type": "string"},
                             "element": {"type": "string"}},
                            ["app", "element"]),
             fn=app_click),
    ]


# ----------------------------- Shell -----------------------------
def make_shell_tool(policy) -> Tool:
    def run_shell(command: str) -> str:
        reason = screen_shell(command, policy)
        if reason:
            return f"BLOCKED by security policy: {reason}. Tell the user plainly."
        try:
            p = subprocess.run(
                command, shell=True, capture_output=True, text=True,
                timeout=_SHELL_TIMEOUT, cwd=policy.workspace or None,
            )
        except subprocess.TimeoutExpired:
            return "error: command timed out"
        except Exception as e:
            return f"error: {e}"
        out = (p.stdout or "") + (("\n" + p.stderr) if p.stderr else "")
        return DATA_FRAME_HEADER + (out.strip()[:3000] or f"(exit {p.returncode}, no output)")

    return Tool(
        # CONFIRM is the floor; screen_shell hard-denies dangerous patterns
        # before execution regardless of confirmation.
        spec=ToolSpec("run_shell", base_risk=Risk.CONFIRM),
        description="Run a shell command in the workspace and return its "
                    "output. For safe, reversible commands only.",
        parameters={"type": "object", "properties": {
            "command": {"type": "string"}}, "required": ["command"]},
        fn=run_shell,
    )


def register_macos_tools(reg, cfg, resolve, policy, sink=None):
    """Register macOS tools per config. No-op on non-Mac hosts."""
    if sys.platform != "darwin":
        return []
    t = cfg.section("agent", "tools")
    added = []

    # Lazy vision model — only built if a screen tool needs it (~2GB pull).
    vision = None
    needs_vision = any((t.get(k, {}) or {}).get("enabled", False)
                       for k in ("see_screen", "point_screen"))
    if needs_vision:
        from .vision import VisionModel
        vis_cfg = cfg.section("agent", "vision")
        vision = VisionModel(
            repo=vis_cfg.get("model", "mlx-community/Qwen2-VL-2B-Instruct-4bit"),
            max_tokens=int(vis_cfg.get("max_tokens", 160)))

    def on(key, default=True):
        return (t.get(key, {}) or {}).get("enabled", default)

    builders = {
        "notes_create": lambda: make_note_create_tool(),
        "notes_list": lambda: make_note_list_tool(),
        "reminder_create": lambda: make_reminder_create_tool(),
        "set_alarm": lambda: make_alarm_tool(),
        "calendar_list": lambda: make_calendar_list_tool(),
        "calendar_create": lambda: make_calendar_create_tool(),
        "open_app": lambda: make_open_app_tool(),
        "open_path": lambda: make_open_path_tool(resolve),
        "set_volume": lambda: make_volume_tool(),
        "play_music": lambda: make_music_tool(),
        "run_shell": lambda: make_shell_tool(policy),
        "see_screen": lambda: make_see_screen_tool(vision),
        "point_screen": lambda: make_point_screen_tool(vision, sink),
    }
    # Opt-IN (default off): shell for safety; screen tools pull a ~2GB
    # vision model (point_screen additionally needs the UI overlay running).
    opt_in = {"run_shell", "see_screen", "point_screen"}
    for key, build in builders.items():
        if on(key, default=(key not in opt_in)):
            tool = build()
            reg.register(tool)
            added.append(tool.spec.name)

    # A8 screen/browser control — opt-in, bounded takeover sessions.
    ctl_cfg = cfg.section("agent", "control")
    if ctl_cfg.get("enabled", False):
        from .control import ControlManager
        ctl = ControlManager(
            browser=ctl_cfg.get("browser", "Google Chrome"),
            max_steps=int(ctl_cfg.get("max_steps", 25)),
            timeout_s=float(ctl_cfg.get("timeout_s", 180)))
        for tool in make_control_tools(ctl):
            reg.register(tool)
            added.append(tool.spec.name)
    return added
