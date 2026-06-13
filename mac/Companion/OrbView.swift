import SwiftUI

/// The ambient presence — a soft pulsing orb whose color/animation reflects
/// state. Her-style: calm, warm, presence over chrome.
struct OrbView: View {
    let state: BridgeClient.AppState
    @State private var pulse = false

    private var tint: Color {
        switch state {
        case .idle:      return Color(red: 0.55, green: 0.60, blue: 0.75)
        case .listening: return Color(red: 0.40, green: 0.75, blue: 0.85)
        case .thinking:  return Color(red: 0.85, green: 0.70, blue: 0.45)
        case .speaking:  return Color(red: 0.95, green: 0.55, blue: 0.50)
        }
    }

    var body: some View {
        ZStack {
            Circle()
                .fill(RadialGradient(colors: [tint.opacity(0.9), tint.opacity(0.15)],
                                     center: .center, startRadius: 4, endRadius: 130))
                .frame(width: 220, height: 220)
                .blur(radius: 8)
                .scaleEffect(pulse ? 1.06 : 0.94)
                .animation(.easeInOut(duration: state == .idle ? 3.5 : 1.2)
                            .repeatForever(autoreverses: true), value: pulse)
            Circle()
                .fill(tint.opacity(0.85))
                .frame(width: 90, height: 90)
                .blur(radius: 2)
        }
        .onAppear { pulse = true }
        .accessibilityLabel("Assistant \(state.rawValue)")
    }
}
