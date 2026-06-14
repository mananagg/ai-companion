import SwiftUI

/// MYRA — the OS1 ring, orange hue, transparent. Lives bottom-right by the
/// Dock. The ring reacts to state: calm breathing when idle, livelier when
/// listening/thinking/speaking. No window chrome, no background.
struct MyraView: View {
    @ObservedObject var bridge: BridgeClient

    @State private var phase: CGFloat = 0
    @State private var breathe = false

    // The Her orange.
    private let orange = Color(red: 0.85, green: 0.33, blue: 0.16)

    private var amp: CGFloat {
        switch bridge.state {
        case .idle:      return 0.25
        case .listening: return 0.7
        case .thinking:  return 0.5
        case .speaking:  return 1.0
        }
    }
    // Resting = design 1 (flat ∞∞); active = lean toward design 2.
    private var morph: CGFloat {
        switch bridge.state {
        case .idle:      return 0.0
        case .listening: return 0.35
        case .thinking:  return 0.5
        case .speaking:  return 0.65
        }
    }

    var body: some View {
        ZStack {
            // Soft glow underlay for presence (still light — one blurred copy).
            RingShape(morph: morph, phase: phase, amp: amp)
                .stroke(orange.opacity(0.35),
                        style: StrokeStyle(lineWidth: 6, lineCap: .round, lineJoin: .round))
                .blur(radius: 10)
            RingShape(morph: morph, phase: phase, amp: amp)
                .stroke(
                    LinearGradient(colors: [orange, orange.opacity(0.75)],
                                   startPoint: .topLeading, endPoint: .bottomTrailing),
                    style: StrokeStyle(lineWidth: 2.4, lineCap: .round, lineJoin: .round)
                )
        }
        .frame(width: 150, height: 110)
        .scaleEffect(breathe ? 1.03 : 0.98)
        .animation(.easeInOut(duration: bridge.state == .idle ? 3.2 : 1.0)
                    .repeatForever(autoreverses: true), value: breathe)
        .onAppear {
            breathe = true
            // Continuous phase travel = the living shimmer.
            withAnimation(.linear(duration: 6).repeatForever(autoreverses: false)) {
                phase = .pi * 2
            }
        }
        .contentShape(Rectangle())
        .help(bridge.state.rawValue.capitalized)
    }
}
