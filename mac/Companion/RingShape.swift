import SwiftUI

/// The OS1 ring from *Her* — a calligraphic multi-loop line, drawn
/// parametrically so it's seamless (no start/end tail) and can breathe + wave.
///
/// Pure periodic functions over t∈[0,2π] guarantee the curve closes on itself
/// with matching tangents → no visible seam. `loops` sets how many lobes
/// (3 = the design-1 look). `morph` pinches the middle toward design-2.
/// `phase` travels a wave along the line; `amp` scales how lively it is
/// (louder when MYRA speaks).
struct RingShape: Shape {
    var morph: CGFloat        // 0 = flat loops, 1 = pinched figure-8 lift
    var phase: CGFloat        // travelling-wave phase (radians)
    var amp: CGFloat          // liveliness 0…1
    var loops: Int = 3

    var animatableData: AnimatablePair<CGFloat, AnimatablePair<CGFloat, CGFloat>> {
        get { .init(morph, .init(phase, amp)) }
        set { morph = newValue.first; phase = newValue.second.first; amp = newValue.second.second }
    }

    func path(in rect: CGRect) -> Path {
        var p = Path()
        let cx = rect.midX, cy = rect.midY
        // Extra inset so the soft glow fades INSIDE the frame (no boxy halo).
        let W = rect.width * 0.36
        let H = rect.height * 0.26
        let steps = 360
        let n = CGFloat(loops)

        for i in 0...steps {
            let t = CGFloat(i) / CGFloat(steps) * .pi * 2

            // Horizontal sweep (one pass) × n vertical oscillations = n loops.
            var x = W * cos(t)
            var y = H * sin(n * t)

            // morph: lift/pinch the centre toward the figure-8 (integer freq
            // keeps the curve closed → still seamless).
            y -= morph * H * 0.5 * sin(t) * cos(n * t)

            // Travelling wave — the "alive" shimmer / speaking ripple. Integer
            // frequency (2) so endpoints still coincide.
            let wave = amp * H * 0.22 * sin(2 * t - phase)
            y += wave

            let pt = CGPoint(x: cx + x, y: cy + y)
            if i == 0 { p.move(to: pt) } else { p.addLine(to: pt) }
        }
        p.closeSubpath()
        return p
    }
}
