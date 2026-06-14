import SwiftUI
import AppKit

@main
struct CompanionApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
    var body: some Scene {
        // No WindowGroup — the AppDelegate owns a borderless transparent panel.
        Settings { EmptyView() }
    }
}

/// Owns MYRA's floating ring window: borderless, transparent, always-on-top,
/// parked bottom-right next to the Dock. Also boots the Python core.
final class AppDelegate: NSObject, NSApplicationDelegate {
    private var panel: NSPanel?
    private let bridge = BridgeClient()
    private let core = CoreProcess()

    func applicationDidFinishLaunching(_ notification: Notification) {
        // Background agent — no Dock icon, no menu bar app; just the ring.
        NSApp.setActivationPolicy(.accessory)

        let hosting = NSHostingView(rootView: MyraView(bridge: bridge))
        let size = NSSize(width: 170, height: 130)

        let panel = NSPanel(
            contentRect: NSRect(origin: .zero, size: size),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered, defer: false)
        panel.isFloatingPanel = true
        panel.level = .floating
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.contentView = hosting
        panel.isMovableByWindowBackground = true
        position(panel, size: size)
        panel.orderFrontRegardless()
        self.panel = panel

        core.start()
        connectWhenReady(0)
    }

    /// Bottom-right, just right of the Dock area.
    private func position(_ panel: NSPanel, size: NSSize) {
        guard let screen = NSScreen.main else { return }
        let vf = screen.visibleFrame
        let x = vf.maxX - size.width - 16
        let y = vf.minY + 16
        panel.setFrameOrigin(NSPoint(x: x, y: y))
    }

    private func connectWhenReady(_ attempt: Int) {
        bridge.connect()
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.0) { [weak self] in
            guard let self else { return }
            if !self.bridge.connected && attempt < 25 {
                self.connectWhenReady(attempt + 1)
            }
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        core.stop()
    }
}
