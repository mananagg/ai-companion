import SwiftUI
import AppKit

/// A7 "Show Me" — a full-screen, transparent, CLICK-THROUGH overlay where
/// MYRA points at things while she explains them (the Clicky technique:
/// one borderless panel above everything; input passes through).
@MainActor
final class PointerOverlay {
    private var panel: NSPanel?
    private var hideTask: Task<Void, Never>?
    private let state = PointerState()

    func show(xFrac: Double, yFrac: Double, label: String) {
        ensurePanel()
        guard let screen = NSScreen.main else { return }
        let f = screen.frame
        // Screen coords: capture origin is top-left; AppKit's is bottom-left.
        state.point = CGPoint(x: f.minX + f.width * xFrac,
                              y: f.minY + f.height * (1.0 - yFrac))
        state.label = label
        state.visible = true
        panel?.orderFrontRegardless()
        hideTask?.cancel()
        hideTask = Task { [weak self] in
            try? await Task.sleep(for: .seconds(7))
            guard let self, !Task.isCancelled else { return }
            self.state.visible = false
            self.panel?.orderOut(nil)
        }
    }

    private func ensurePanel() {
        guard panel == nil, let screen = NSScreen.main else { return }
        let p = NSPanel(contentRect: screen.frame,
                        styleMask: [.borderless, .nonactivatingPanel],
                        backing: .buffered, defer: false)
        p.isFloatingPanel = true
        p.level = .screenSaver                    // above everything
        p.backgroundColor = .clear
        p.isOpaque = false
        p.hasShadow = false
        p.ignoresMouseEvents = true               // clicks pass through
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        p.contentView = NSHostingView(rootView: PointerView(state: state))
        panel = p
    }
}

@MainActor
final class PointerState: ObservableObject {
    @Published var point: CGPoint = .zero
    @Published var label: String = ""
    @Published var visible = false
}

struct PointerView: View {
    @ObservedObject var state: PointerState
    @State private var pulse = false
    private let orange = Color(red: 0.88, green: 0.34, blue: 0.15)

    var body: some View {
        GeometryReader { geo in
            if state.visible {
                ZStack {
                    Circle()
                        .stroke(orange, lineWidth: 3)
                        .frame(width: 56, height: 56)
                        .scaleEffect(pulse ? 1.25 : 0.9)
                        .opacity(pulse ? 0.25 : 0.9)
                    Circle()
                        .fill(orange.opacity(0.9))
                        .frame(width: 12, height: 12)
                    if !state.label.isEmpty {
                        Text(state.label)
                            .font(.system(.caption, design: .rounded).weight(.medium))
                            .padding(.horizontal, 8).padding(.vertical, 4)
                            .background(.ultraThinMaterial, in: Capsule())
                            .offset(y: 44)
                    }
                }
                // Window coords: convert from screen-global to view-local.
                .position(x: state.point.x - (NSScreen.main?.frame.minX ?? 0),
                          y: (NSScreen.main?.frame.height ?? geo.size.height)
                             - state.point.y)
                .animation(.easeInOut(duration: 0.9).repeatForever(autoreverses: true),
                           value: pulse)
                .onAppear { pulse = true }
            }
        }
        .allowsHitTesting(false)
    }
}
