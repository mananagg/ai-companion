import SwiftUI

/// Ambient presence — a soft pulsing ring whose color reflects state.
/// Lightweight: one gradient, a single scale animation, no heavy blur
/// (the old radial-blur stack was GPU-heavy).
struct OrbView: View {
    let state: BridgeClient.AppState
    @State private var pulse = false

    private var tint: Color {
        switch state {
        case .idle:      return Color(red: 0.55, green: 0.60, blue: 0.78)
        case .listening: return Color(red: 0.38, green: 0.76, blue: 0.86)
        case .thinking:  return Color(red: 0.92, green: 0.72, blue: 0.40)
        case .speaking:  return Color(red: 0.96, green: 0.52, blue: 0.48)
        }
    }

    var body: some View {
        ZStack {
            Circle()
                .fill(tint.opacity(0.16))
                .frame(width: 180, height: 180)
                .scaleEffect(pulse ? 1.08 : 0.96)
            Circle()
                .fill(
                    LinearGradient(colors: [tint, tint.opacity(0.65)],
                                   startPoint: .topLeading, endPoint: .bottomTrailing)
                )
                .frame(width: 96, height: 96)
                .shadow(color: tint.opacity(0.5), radius: 12)
        }
        .animation(.easeInOut(duration: state == .idle ? 3.0 : 1.1)
                    .repeatForever(autoreverses: true), value: pulse)
        .onAppear { pulse = true }
        .accessibilityLabel("Assistant \(state.rawValue)")
    }
}
