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
        case .asleep:    return Color(red: 0.55, green: 0.30, blue: 0.22)
        }
    }

    /// Presence, at a glance — the two questions the ring has to answer
    /// without you saying anything: *is she running* and *did she hear me*.
    ///
    ///   not connected → almost invisible: the core isn't there
    ///   asleep        → a dim ember: running, resting, not listening
    ///   awake         → full brightness: she's with you
    ///
    /// A hidden-when-asleep ring would answer the second question and lose the
    /// first, which is the one that actually bothered us.
    private var intensity: Double {
        if !bridge.connected { return 0.12 }
        return bridge.state == .asleep ? 0.34 : 1.0
    }

    private var statusText: String {
        if !bridge.connected { return "not running" }
        return bridge.state == .asleep ? "asleep — say \"Hey Myra\""
                                       : bridge.state.rawValue
    }

    var body: some View {
        ZStack {
            // Glow. A 6pt stroke blurred by 8 spreads well past the 2.6pt
            // line, so it reads as a grey shadow smeared along the whole
            // circumference rather than light coming off it. Keeping the glow
            // THINNER than the line and blurring it less makes it hug the
            // curve — the line looks lit instead of dirty.
            RingShape(morph: 0, phase: 0, amp: 0)
                .stroke(tint.opacity(0.22 * intensity),
                        style: StrokeStyle(lineWidth: 2.2, lineCap: .round, lineJoin: .round))
                .blur(radius: 3.5)
            // Crisp gradient line.
            RingShape(morph: 0, phase: 0, amp: 0)
                .stroke(
                    LinearGradient(
                        colors: [tint.opacity(0.95 * intensity),
                                 tint.opacity(0.60 * intensity),
                                 tint.opacity(0.95 * intensity)],
                        startPoint: .leading, endPoint: .trailing),
                    style: StrokeStyle(lineWidth: 2.6, lineCap: .round, lineJoin: .round)
                )
        }
        // Additive blending: the glow ADDS light instead of painting a
        // semi-opaque grey over the transparent background, which is what
        // made the halo look like a shadow on any light-coloured window.
        .compositingGroup()
        .blendMode(.plusLighter)
        .frame(width: 230, height: 150)              // generous transparent margin
        .background(Color.clear)
        .animation(.easeInOut(duration: 0.45), value: bridge.state)
        .animation(.easeInOut(duration: 0.45), value: bridge.connected)
        .contentShape(Rectangle())
        .onTapGesture { onTap() }
        .help("MYRA — \(statusText) (click for transcript)")
    }
}
