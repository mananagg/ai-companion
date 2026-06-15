# Companion — macOS Swift shell (Stage A5)

Thin SwiftUI front-end over the portable Python core. The core does all the
work (voice, memory, tools); this app just connects to its WebSocket bridge
and renders presence + transcript + tool activity, with a keyboard fallback.

## Run (no terminal needed)

Just **⌘R** in Xcode. The app launches the Python core itself (`run.py --ui`),
waits for the bridge, and connects — green dot = connected. Orb shows state
(idle/listening/thinking/speaking); transcript + tool chips + confirm bar
update live. Quitting the app stops the core.

- The core path defaults to `~/EGO/ai-companion`. If yours differs, set a
  `COMPANION_ROOT` env var in the scheme (Product → Scheme → Edit → Run →
  Arguments → Environment Variables).
- First launch takes ~10s while models load (the app retries until ready).

## Creating the Xcode project (one-time)

These `.swift` files are the sources. To build:

- Xcode → New → Project → macOS → App
  - Product Name: **Companion**, Interface: **SwiftUI**, Language: **Swift**
- Delete the auto-generated `ContentView.swift` / `<App>.swift`
- Drag the **six** files in `Companion/` into the project (check *Copy if needed*):
  `CompanionApp.swift`, `MyraView.swift`, `RingShape.swift`,
  `TranscriptView.swift`, `BridgeClient.swift`, `CoreProcess.swift`
- **Click the ring** to show/hide the testing transcript.
- **Turn OFF App Sandbox** — target → Signing & Capabilities → remove
  **App Sandbox** (✕). Required so the app can spawn the Python core and open
  the localhost socket. (Local dev tool, not App Store.)
- Run (⌘R)

No third-party packages — only SwiftUI + Foundation (URLSessionWebSocketTask).

## Architecture

```
voice ─┐
       ├─► Python core ──► WebSocket bridge (core/bridge.py) ──► SwiftUI app
keyboard┘     (brain)         ws://127.0.0.1:8765                (this shell)
```

Bridge is localhost-only. Voice stays the primary interface; the UI is a
window onto it, not a replacement. Later: bundle the core inside the app and
launch it automatically (Stage A5 packaging).
