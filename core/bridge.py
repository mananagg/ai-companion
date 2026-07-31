"""UI bridge (Stage A5) — decouples the portable core from the Swift shell.

The dialogue engine emits structured events to an EventSink; the Swift app
connects to a local WebSocket and renders them (transcript, state orb, tool
activity, memory). Default sink is a no-op, so headless/voice-only is
unchanged. Bind is localhost-only — never exposed off-machine.

Event shape (JSON):  {"type": <kind>, ...fields}
  state      : {"value": "idle|listening|thinking|speaking"}
  user       : {"text": ...}            transcript of the user
  ai         : {"text": ...}            spoken assistant text (full turn)
  ai_delta   : {"text": ...}            streamed token (live caption)
  tool       : {"name":..., "args":..., "verdict":...}
  confirm    : {"prompt": ...}          a confirm-before-harm ask
  fact       : {"subject":..., "content":...}
  notice     : {"text": ...}            misc status line

Commands FROM the UI (client→server JSON):
  {"cmd": "say", "text": ...}           inject a text turn (keyboard input)
  {"cmd": "confirm", "value": true}     answer a pending confirm
"""
import asyncio
import json
import queue
import threading
from abc import ABC, abstractmethod
from typing import Optional


class EventSink(ABC):
    @abstractmethod
    def emit(self, event: dict) -> None: ...

    def next_command(self, timeout: Optional[float] = None) -> Optional[dict]:
        """Block for a UI command, or None. Default: no UI, no commands."""
        return None


class NullSink(EventSink):
    """Headless default — drops events, yields no commands."""
    def emit(self, event: dict) -> None:
        pass


class WebSocketBridge(EventSink):
    """Runs an asyncio WebSocket server on a background thread. emit() is
    thread-safe (called from the dialogue thread); commands from clients are
    funneled into a thread-safe queue the engine can poll."""

    def __init__(self, host: str = "127.0.0.1", port: int = 8765,
                 history: int = 200):
        self.host = host
        self.port = port
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._clients: set = set()
        self._cmd_q: "queue.Queue[dict]" = queue.Queue()
        # Replay buffer so a UI connecting mid-session sees recent context.
        self._history: list = []
        self._history_max = history
        self._ready = threading.Event()

    # ---- lifecycle ----
    def start(self):
        # Refuse to start if a core is already bound to the port — otherwise
        # each app launch piles up another orphan core talking over the mic.
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            in_use = s.connect_ex((self.host, self.port)) == 0
        finally:
            s.close()
        if in_use:
            print(f"[ ui: a core is already running on {self.host}:{self.port} "
                  "— exiting this duplicate ]")
            import os
            os._exit(0)
        self._thread = threading.Thread(target=self._run, name="ui-bridge",
                                         daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5)
        print(f"[ ui: bridge on ws://{self.host}:{self.port} ]")

    def _run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._serve())
        self._loop.run_forever()

    async def _serve(self):
        import logging
        import websockets
        # Non-WebSocket hits (a browser opening the URL, a port probe) raise
        # InvalidUpgrade and spam tracebacks. They're harmless — quiet them.
        logging.getLogger("websockets.server").setLevel(logging.CRITICAL)
        self._server = await websockets.serve(
            self._handler, self.host, self.port,
            process_request=self._reject_plain_http)
        self._ready.set()

    @staticmethod
    async def _reject_plain_http(connection, request):
        """Answer a plain HTTP GET with a friendly 426 instead of a stack
        trace, so visiting the URL in a browser is graceful."""
        import websockets
        if request.headers.get("Upgrade", "").lower() != "websocket":
            return connection.respond(
                426, "This is the Companion WebSocket bridge. "
                     "Connect the Swift app, not a browser.\n")
        return None

    async def _handler(self, ws):
        self._clients.add(ws)
        try:
            for ev in list(self._history):            # replay
                await ws.send(json.dumps(ev))
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                if isinstance(msg, dict) and "cmd" in msg:
                    self._cmd_q.put(msg)
        except Exception:
            pass
        finally:
            self._clients.discard(ws)

    # ---- EventSink ----
    def emit(self, event: dict) -> None:
        self._history.append(event)
        if len(self._history) > self._history_max:
            self._history = self._history[-self._history_max:]
        if self._loop is None:
            return
        data = json.dumps(event)
        async def _broadcast():
            dead = []
            for ws in self._clients:
                try:
                    await ws.send(data)
                except Exception:
                    dead.append(ws)
            for ws in dead:
                self._clients.discard(ws)
        try:
            asyncio.run_coroutine_threadsafe(_broadcast(), self._loop)
        except Exception:
            pass

    def next_command(self, timeout: Optional[float] = None) -> Optional[dict]:
        try:
            return self._cmd_q.get(timeout=timeout)
        except queue.Empty:
            return None


class RingSink(EventSink):
    """Wraps another sink and mirrors state changes onto the in-process ring.

    A wrapper rather than a branch inside the dialogue engine: the engine
    already emits exactly the events the ring needs, so the ring is just
    another listener. Keeps the WebSocket bridge working unchanged for
    anything else that wants to attach.
    """

    def __init__(self, inner: EventSink, ring):
        self._inner, self._ring = inner, ring

    def emit(self, event: dict) -> None:
        try:
            if event.get("type") == "state":
                self._ring.set_state(event.get("value", "idle"))
                self._ring.pump()      # render the change now, not next frame
        except Exception:
            pass                      # the ring must never break the voice loop
        self._inner.emit(event)

    def start(self):
        if hasattr(self._inner, "start"):
            self._inner.start()

    def stop(self):
        try:
            self._ring.stop()
        finally:
            if hasattr(self._inner, "stop"):
                self._inner.stop()

    def pump(self):
        self._ring.pump()


def build_sink(cfg) -> EventSink:
    u = cfg.section("ui")
    inner = NullSink() if not u.get("enabled", False) else WebSocketBridge(
        host=u.get("host", "127.0.0.1"), port=int(u.get("port", 8765)))

    # The ring is drawn by THIS process, so it lives and dies with her — no
    # separate app to outlive the core, fight for the mic, or need rebuilding.
    o = cfg.section("overlay")
    if o.get("enabled", True):
        from .overlay import RingOverlay, available
        if available():
            ring = RingOverlay(cfg)
            if ring.start():
                print("[ ring: drawn in-process (no Xcode, quits with her) ]")
                return RingSink(inner, ring)
        else:
            print("[ ring: pyobjc missing — run: "
                  "pip install pyobjc-framework-Cocoa pyobjc-framework-Quartz ]")
    return inner
