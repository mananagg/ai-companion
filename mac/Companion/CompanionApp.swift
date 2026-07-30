import SwiftUI
import AppKit
import Combine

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
    private var transcriptPanel: NSPanel?
    private let bridge = BridgeClient()
    private let core = CoreProcess()
    private let pointer = PointerOverlay()
    private var pointObserver: AnyCancellable?

    func applicationDidFinishLaunching(_ notification: Notification) {
        // Background agent — no Dock icon, no menu bar app; just the ring.
        NSApp.setActivationPolicy(.accessory)

        let hosting = NSHostingView(
            rootView: MyraView(bridge: bridge, onTap: { [weak self] in
                self?.toggleTranscript()
            }))
        let size = NSSize(width: 230, height: 150)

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

        // ATTACH-FIRST. With the launchd service installed, a core is already
        // running and holding the microphone; spawning another here would give
        // us two MYRAs fighting over the mic and answering in stereo. So try
        // the bridge first and only start our own core if nothing answers.
        attachOrStartCore()

        // A7: draw the on-screen pointer whenever the core sends one.
        pointObserver = bridge.$pointRequest.sink { [weak self] req in
            guard let self, let r = req else { return }
            self.pointer.show(xFrac: r.x, yFrac: r.y, label: r.label)
        }
    }


    /// Connect to an already-running core if there is one; otherwise start our
    /// own. Probing the port is cheap and unambiguous — the service either has
    /// the bridge open or it doesn't.
    private func attachOrStartCore() {
        if isCoreListening() {
            NSLog("[myra] attaching to the running core (launchd service)")
            connectWhenReady(0)
            return
        }
        NSLog("[myra] no core found — starting one")
        core.start()
        connectWhenReady(0)
    }

    private func isCoreListening(host: String = "127.0.0.1",
                                 port: UInt16 = 8765) -> Bool {
        let sock = socket(AF_INET, SOCK_STREAM, 0)
        guard sock >= 0 else { return false }
        defer { close(sock) }
        var addr = sockaddr_in()
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = port.bigEndian
        inet_pton(AF_INET, host, &addr.sin_addr)
        let ok = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                connect(sock, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) == 0
            }
        }
        return ok
    }

    /// Bottom-right, just right of the Dock area.
    private func position(_ panel: NSPanel, size: NSSize) {
        guard let screen = NSScreen.main else { return }
        let vf = screen.visibleFrame
        let x = vf.maxX - size.width - 16
        let y = vf.minY + 16
        panel.setFrameOrigin(NSPoint(x: x, y: y))
    }

    /// Show/hide the testing transcript, anchored above the ring.
    private func toggleTranscript() {
        if let tp = transcriptPanel {
            tp.isVisible ? tp.orderOut(nil) : tp.orderFrontRegardless()
            return
        }
        let size = NSSize(width: 320, height: 380)
        let tp = NSPanel(contentRect: NSRect(origin: .zero, size: size),
                         styleMask: [.borderless, .nonactivatingPanel],
                         backing: .buffered, defer: false)
        tp.isFloatingPanel = true
        tp.level = .floating
        tp.backgroundColor = .clear
        tp.isOpaque = false
        tp.hasShadow = true
        tp.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        tp.contentView = NSHostingView(rootView: TranscriptView(bridge: bridge))
        if let screen = NSScreen.main {
            let vf = screen.visibleFrame
            tp.setFrameOrigin(NSPoint(x: vf.maxX - size.width - 16, y: vf.minY + 160))
        }
        tp.orderFrontRegardless()
        transcriptPanel = tp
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
