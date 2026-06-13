# Companion — macOS Swift shell (Stage A5)

Thin SwiftUI front-end over the portable Python core. The core does all the
work (voice, memory, tools); this app just connects to its WebSocket bridge
and renders presence + transcript + tool activity, with a keyboard fallback.

## Run

1. Start the core with the bridge enabled:
   ```bash
   .venv/bin/python run.py --ui          # voice + bridge on ws://127.0.0.1:8765
   ```
2. Open the app in Xcode and run it (⌘R). It connects to the bridge,
   shows the state orb (idle/listening/thinking/speaking), live transcript,
   recent tool calls, and surfaces confirm-before-harm prompts as a Yes/No bar.

## Creating the Xcode project (one-time)

These `.swift` files are the sources. To build:

- Xcode → New → Project → macOS → App
  - Product Name: **Companion**, Interface: **SwiftUI**, Language: **Swift**
- Delete the auto-generated `ContentView.swift` / `<App>.swift`
- Drag the four files in `Companion/` into the project (check *Copy if needed*)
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
