"""The ring — drawn by the core itself, in Python. No Xcode, no second app.

Why this replaced the Swift app:

The ring was a separate SwiftUI application talking to the core over a
WebSocket. That bought nothing and cost three real bugs:

  1. It had its own lifecycle, so it outlived the core — a ring still sitting
     on screen after MYRA was gone, un-killable by any obvious command
     (`pkill run.py` misses it; it's a different process, and launchd
     restarts it).
  2. It started its OWN core if it couldn't find one, so two MYRAs fought
     over the microphone.
  3. Changing it meant opening Xcode and rebuilding, so a stale binary kept
     old behaviour no matter what the source said.

Drawing it here removes all three by construction: same process, same
lifetime. When the core exits the ring goes with it, because it is her.

Implementation: AppKit through PyObjC — the same NSPanel the Swift app used,
just created from Python. Borderless, transparent, click-through, floating
above everything, parked bottom-right.

The visual is the OS1 ring from *Her*: three seamless loops, static, with a
glow that ADDS light rather than laying grey over the desktop. Brightness is
presence — faint means resting, bright means she's with you.
"""
import math
import threading
from typing import Optional

_STATE_ALPHA = {          # how present she looks, by state
    "asleep": 0.30,
    "idle": 0.55,
    "listening": 1.0,
    "thinking": 0.85,
    "speaking": 1.0,
}
_STATE_TINT = {           # (r, g, b) — subtle shift, no motion
    "asleep": (0.55, 0.30, 0.22),
    "idle": (0.88, 0.34, 0.15),
    "listening": (0.92, 0.45, 0.20),
    "thinking": (0.86, 0.40, 0.22),
    "speaking": (0.96, 0.42, 0.18),
}


def available() -> bool:
    try:
        import AppKit  # noqa: F401
        return True
    except Exception:
        return False


class RingOverlay:
    """A floating ring that mirrors MYRA's state.

    Must be driven from the process's main thread — AppKit is not thread-safe
    and will crash or silently no-op otherwise. `start()` therefore installs
    the window and expects `pump()` to be called from the main loop, which is
    also how we avoid taking over the app with a blocking NSApplication run.
    """

    def __init__(self, cfg=None):
        self._state = "asleep"
        self._panel = None
        self._view = None
        self._lock = threading.Lock()
        o = cfg.section("overlay") if cfg is not None else None
        self.enabled = bool(o.get("enabled", True)) if o else True
        self.width = float(o.get("width", 230)) if o else 230.0
        self.height = float(o.get("height", 150)) if o else 150.0
        self.margin = float(o.get("margin", 16)) if o else 16.0

    # ---- lifecycle ----
    def start(self) -> bool:
        if not self.enabled or not available():
            return False
        try:
            import AppKit
            import objc
            from Quartz import CGPathCreateMutable  # noqa: F401  (probe)
        except Exception as e:
            print(f"[ ring: unavailable ({e}) ]")
            return False

        import AppKit

        state_ref = self

        class _RingView(AppKit.NSView):
            def drawRect_(self, rect):
                state_ref._draw(self, rect)

        app = AppKit.NSApplication.sharedApplication()
        # .accessory = no Dock icon, no menu bar. It's a HUD, not an app.
        app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)

        frame = AppKit.NSMakeRect(0, 0, self.width, self.height)
        panel = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            frame,
            AppKit.NSWindowStyleMaskBorderless
            | AppKit.NSWindowStyleMaskNonactivatingPanel,
            AppKit.NSBackingStoreBuffered, False)
        panel.setFloatingPanel_(True)
        panel.setLevel_(AppKit.NSFloatingWindowLevel)
        panel.setOpaque_(False)
        panel.setBackgroundColor_(AppKit.NSColor.clearColor())
        panel.setHasShadow_(False)
        # Click-through: it must never steal a click from what's underneath.
        panel.setIgnoresMouseEvents_(True)
        panel.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary)

        view = _RingView.alloc().initWithFrame_(frame)
        panel.setContentView_(view)
        self._position(panel)
        panel.orderFrontRegardless()
        self._panel, self._view = panel, view
        return True

    def _position(self, panel):
        import AppKit
        screen = AppKit.NSScreen.mainScreen()
        if screen is None:
            return
        vf = screen.visibleFrame()
        x = vf.origin.x + vf.size.width - self.width - self.margin
        y = vf.origin.y + self.margin
        panel.setFrameOrigin_(AppKit.NSMakePoint(x, y))

    def stop(self):
        """Take the ring down. Called on shutdown — and because we're in the
        same process, a crash takes it with us too."""
        panel, self._panel = self._panel, None
        if panel is not None:
            try:
                panel.orderOut_(None)
                panel.close()
            except Exception:
                pass

    def pump(self):
        """Service pending AppKit events. Cheap; call from the main loop."""
        if self._panel is None:
            return
        try:
            import AppKit
            app = AppKit.NSApplication.sharedApplication()
            while True:
                ev = app.nextEventMatchingMask_untilDate_inMode_dequeue_(
                    AppKit.NSEventMaskAny, None,
                    AppKit.NSDefaultRunLoopMode, True)
                if ev is None:
                    break
                app.sendEvent_(ev)
        except Exception:
            pass

    # ---- state ----
    def set_state(self, state: str):
        state = (state or "idle").lower()
        if state not in _STATE_ALPHA:
            return
        with self._lock:
            if state == self._state:
                return
            self._state = state
        if self._view is not None:
            try:
                self._view.setNeedsDisplay_(True)
            except Exception:
                pass

    # ---- drawing ----
    def _ring_path(self, w: float, h: float):
        """Three seamless loops — the OS1 figure, as one continuous curve."""
        import AppKit
        path = AppKit.NSBezierPath.bezierPath()
        cx, cy = w / 2.0, h / 2.0
        rx, ry = w * 0.30, h * 0.34
        steps = 240
        for i in range(steps + 1):
            t = (i / steps) * 2.0 * math.pi
            # A rose-like curve: r modulated by 3 lobes, giving three loops
            # that close cleanly with no visible seam.
            r = 1.0 + 0.34 * math.cos(3.0 * t)
            x = cx + rx * r * math.cos(t)
            y = cy + ry * r * math.sin(t)
            pt = AppKit.NSMakePoint(x, y)
            if i == 0:
                path.moveToPoint_(pt)
            else:
                path.lineToPoint_(pt)
        path.closePath()
        return path

    def _draw(self, view, rect):
        import AppKit
        with self._lock:
            state = self._state
        alpha = _STATE_ALPHA.get(state, 0.55)
        r, g, b = _STATE_TINT.get(state, _STATE_TINT["idle"])

        AppKit.NSColor.clearColor().set()
        AppKit.NSRectFill(rect)

        ctx = AppKit.NSGraphicsContext.currentContext()
        ctx.saveGraphicsState()
        # Additive-ish: draw the glow first at low alpha, then the crisp line
        # on top. A wide blurred stroke reads as a grey smear on a light
        # desktop; a tight one reads as light.
        path = self._ring_path(rect.size.width, rect.size.height)

        glow = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(
            r, g, b, 0.22 * alpha)
        glow.set()
        path.setLineWidth_(5.0)
        path.setLineCapStyle_(AppKit.NSLineCapStyleRound)
        path.setLineJoinStyle_(AppKit.NSLineJoinStyleRound)
        path.stroke()

        line = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(
            min(1.0, r + 0.05), g, b, 0.95 * alpha)
        line.set()
        path.setLineWidth_(2.2)
        path.stroke()
        ctx.restoreGraphicsState()
