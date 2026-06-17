import SwiftUI

/// MYRA — the OS1 ring, orange hue, transparent. Static (no animation, by
/// request): a clean, smooth three-loop line with a soft glow. A faint colour
/// shift hints at her state without any motion. Click to toggle the transcript.
struct MyraView: View {
    @ObservedObject var bridge: BridgeClient
    var onTap: () -> Void = {}

    private let orange = Color(red: 0.88, green: 0.34, blue: 0.15)

    // Subtle, motionless state cue: a touch brighter/cooler by state.
    private var tint: Color {
        switch bridge.state {
        case .idle:      return orange
        case .listening: return Color(red: 0.92, green: 0.45, blue: 0.20)
        case .thinking:  return Color(red: 0.86, green: 0.40, blue: 0.22)
        case .speaking:  return Color(red: 0.96, green: 0.42, blue: 0.18)
        }
    }

    var body: some View {
        ZStack {
            // Soft outer glow — inset proportions keep it from touching the
            // frame edge, so there's no rectangular halo / box.
            RingShape(morph: 0, phase: 0, amp: 0)
                .stroke(tint.opacity(0.30),
                        style: StrokeStyle(lineWidth: 6, lineCap: .round, lineJoin: .round))
                .blur(radius: 8)
            // Crisp gradient line.
            RingShape(morph: 0, phase: 0, amp: 0)
                .stroke(
                    LinearGradient(
                        colors: [tint.opacity(0.95), tint.opacity(0.6), tint.opacity(0.95)],
                        startPoint: .leading, endPoint: .trailing),
                    style: StrokeStyle(lineWidth: 2.6, lineCap: .round, lineJoin: .round)
                )
        }
        .frame(width: 230, height: 150)              // generous transparent margin
        .background(Color.clear)
        .animation(.easeInOut(duration: 0.4), value: bridge.state)
        .contentShape(Rectangle())
        .onTapGesture { onTap() }
        .help("MYRA — \(bridge.state.rawValue) (click for transcript)")
    }
}
