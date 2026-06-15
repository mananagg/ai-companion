import SwiftUI

/// MYRA — the OS1 ring, orange hue, transparent. Three loops, seamless,
/// reactive: calm breathing when idle, a livelier travelling wave when she
/// listens/thinks/speaks. Click to toggle the transcript (testing).
struct MyraView: View {
    @ObservedObject var bridge: BridgeClient
    var onTap: () -> Void = {}

    @State private var phase: CGFloat = 0
    @State private var breathe = false

    private let orange = Color(red: 0.85, green: 0.33, blue: 0.16)

    private var amp: CGFloat {
        switch bridge.state {
        case .idle:      return 0.18
        case .listening: return 0.6
        case .thinking:  return 0.45
        case .speaking:  return 1.0
        }
    }
    private var morph: CGFloat {
        switch bridge.state {
        case .idle:      return 0.0
        case .listening: return 0.25
        case .thinking:  return 0.4
        case .speaking:  return 0.55
        }
    }
    // Wave travels fast while speaking, slow at rest.
    private var waveDuration: Double {
        switch bridge.state {
        case .speaking:  return 1.4
        case .listening: return 2.4
        case .thinking:  return 2.0
        case .idle:      return 6.0
        }
    }

    var body: some View {
        ZStack {
            RingShape(morph: morph, phase: phase, amp: amp)
                .stroke(orange.opacity(0.30),
                        style: StrokeStyle(lineWidth: 6, lineCap: .round, lineJoin: .round))
                .blur(radius: 9)
            RingShape(morph: morph, phase: phase, amp: amp)
                .stroke(
                    LinearGradient(colors: [orange, orange.opacity(0.72)],
                                   startPoint: .leading, endPoint: .trailing),
                    style: StrokeStyle(lineWidth: 2.4, lineCap: .round, lineJoin: .round)
                )
        }
        .frame(width: 190, height: 120)
        .scaleEffect(breathe ? 1.03 : 0.97)
        .animation(.easeInOut(duration: bridge.state == .idle ? 3.4 : 1.0)
                    .repeatForever(autoreverses: true), value: breathe)
        .onAppear { breathe = true; startWave() }
        .onChange(of: bridge.state) { _, _ in startWave() }
        .contentShape(Rectangle())
        .onTapGesture { onTap() }
        .help("MYRA — \(bridge.state.rawValue) (click for transcript)")
    }

    private func startWave() {
        phase = 0
        withAnimation(.linear(duration: waveDuration).repeatForever(autoreverses: false)) {
            phase = .pi * 2
        }
    }
}
