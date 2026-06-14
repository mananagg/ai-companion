import SwiftUI

/// The OS1 ring from *Her* — a hand-drawn calligraphic loop. Drawn
/// parametrically so it can breathe and react.
///
/// `morph` blends the two reference designs:
///   0.0 → the flat triple-loop (∞∞, "design 1", resting)
///   1.0 → the pinched figure-eight that lifts in the middle ("design 2")
/// `phase` animates the line (a travelling wobble = "alive"), and `amp`
/// scales how much it reacts (louder when she's speaking/listening).
struct RingShape: Shape {
    var morph: CGFloat        // 0…1 between the two designs
    var phase: CGFloat        // animation phase (radians)
    var amp: CGFloat          // reactivity 0…1

    // Let SwiftUI animate the parameters smoothly.
    var animatableData: AnimatablePair<CGFloat, AnimatablePair<CGFloat, CGFloat>> {
        get { .init(morph, .init(phase, amp)) }
        set { morph = newValue.first; phase = newValue.second.first; amp = newValue.second.second }
    }

    func path(in rect: CGRect) -> Path {
        var p = Path()
        let w = rect.width, h = rect.height
        let cx = rect.midX, cy = rect.midY
        let R = min(w, h) * 0.34          // overall radius
        let steps = 240

        // A lemniscate-style double loop: x spans two lobes, y pinches in the
        // middle and — as morph rises — the center lifts into the figure-8.
        for i in 0...steps {
            let t = CGFloat(i) / CGFloat(steps) * .pi * 2
            let denom = 1 + pow(sin(t), 2)
            // Two side lobes (∞). Width slightly wider than tall.
            var x = R * 1.55 * cos(t) / denom
            var y = R * sin(t) * cos(t) / denom * 2.0

            // morph: lift the middle into a heart-ward pinch (design 2).
            let lift = morph * R * 0.45 * pow(cos(t), 2) * (sin(t) >= 0 ? 1 : -1)
            y -= lift

            // phase wobble — the "alive" shimmer, scaled by amp.
            let wob = amp * R * 0.05 * sin(3 * t + phase)
            x += wob * sin(t)
            y += wob * cos(t)

            let pt = CGPoint(x: cx + x, y: cy + y)
            if i == 0 { p.move(to: pt) } else { p.addLine(to: pt) }
        }
        p.closeSubpath()
        return p
    }
}
