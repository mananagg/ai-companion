import SwiftUI

/// MYRA — the OS1 ring, orange hue, transparent. Three loops, seamless.
/// The animation is driven by MYRA's LIVE speech amplitude (streamed from the
/// core), not a canned loop: the line flows while she talks and settles to a
/// calm resting ring when she's quiet. Click to toggle the testing transcript.
struct MyraView: View {
    @ObservedObject var bridge: BridgeClient
    var onTap: () -> Void = {}

    @State private var phase: CGFloat = 0          // travels only while speaking
    @State private var smoothLevel: CGFloat = 0    // eased amplitude
    @State private var idleBreath: CGFloat = 0     // tiny life when silent

    private let orange = Color(red: 0.85, green: 0.33, blue: 0.16)
    // 60fps display tick to integrate phase from live amplitude.
    private let tick = Timer.publish(every: 1.0 / 60.0, on: .main, in: .common).autoconnect()

    // Resting wave amplitude: near-flat when silent, grows with the voice.
    private var amp: CGFloat { 0.06 * idleBreath + smoothLevel * 1.1 }
    // Lean toward the figure-8 only as she gets louder — subtle, not a preset.
    private var morph: CGFloat { min(0.5, smoothLevel * 0.7) }

    var body: some View {
        ZStack {
            RingShape(morph: morph, phase: phase, amp: amp)
                .stroke(orange.opacity(0.28),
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
        .onReceive(tick) { _ in step() }
        .contentShape(Rectangle())
        .onTapGesture { onTap() }
        .help("MYRA — \(bridge.state.rawValue) (click for transcript)")
    }

    private func step() {
        // Ease the smoothed level toward the live amplitude (rise fast, fall soft).
        let target = bridge.level
        let k: CGFloat = target > smoothLevel ? 0.35 : 0.08
        smoothLevel += (target - smoothLevel) * k

        // Phase advances in proportion to how much sound there is → the wave
        // travels (flows) only while she's actually speaking. Idle = still.
        phase += 0.04 + smoothLevel * 0.55
        if phase > .pi * 2 { phase -= .pi * 2 }

        // A whisper of breathing when fully silent so she still feels alive.
        idleBreath = smoothLevel < 0.02
            ? min(1, idleBreath + 0.02) : max(0, idleBreath - 0.05)
    }
}
