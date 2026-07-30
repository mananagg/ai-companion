import Foundation
import Combine

/// Connects to the Python core's WebSocket bridge and decodes events.
/// Thin adapter — all intelligence lives in the portable core.
@MainActor
final class BridgeClient: ObservableObject {
    /// `asleep` is the wake-gated resting state: the core is running and
    /// healthy but ignoring everything until the wake phrase. It has to be a
    /// real case — without it the state message silently fails to decode and
    /// the ring keeps showing whatever it showed last, which is exactly the
    /// "I can't tell if she's up" problem.
    enum AppState: String { case idle, listening, thinking, speaking, asleep }

    struct Line: Identifiable {
        let id = UUID()
        let who: String      // "you" or "ai"
        let text: String
    }

    struct ToolEvent: Identifiable {
        let id = UUID()
        let name: String
        let args: String
    }

    @Published var state: AppState = .idle
    @Published var transcript: [Line] = []
    @Published var tools: [ToolEvent] = []
    @Published var pendingConfirm: String?
    @Published var connected = false
    /// Live speech amplitude (0…1) streamed from the core while MYRA talks —
    /// drives the ring. Decays to 0 when she's quiet (no canned loop).
    @Published var level: CGFloat = 0
    /// A7: latest point request (screen fractions + label); consumed by the
    /// pointer overlay.
    @Published var pointRequest: (x: Double, y: Double, label: String)?

    private var task: URLSessionWebSocketTask?
    private let url: URL

    init(host: String = "127.0.0.1", port: Int = 8765) {
        self.url = URL(string: "ws://\(host):\(port)")!
    }

    func connect() {
        // Idempotent: don't stack tasks while one is live/connecting.
        guard task == nil else { return }
        let t = URLSession.shared.webSocketTask(with: url)
        self.task = t
        t.resume()
        receive()          // `connected` flips true on first successful frame
    }

    func disconnect() {
        task?.cancel(with: .goingAway, reason: nil)
        task = nil
        connected = false
    }

    /// Tear down a dead task so the next connect() can retry (core still booting).
    private func failed() {
        connected = false
        task?.cancel()
        task = nil
    }

    /// Inject a typed turn (keyboard input — voice stays primary).
    func say(_ text: String) { send(["cmd": "say", "text": text]) }

    /// Answer a confirm-before-harm prompt from the UI.
    func confirm(_ value: Bool) {
        pendingConfirm = nil
        send(["cmd": "confirm", "value": value])
    }

    private func send(_ obj: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: obj),
              let str = String(data: data, encoding: .utf8) else { return }
        task?.send(.string(str)) { _ in }
    }

    private func receive() {
        task?.receive { [weak self] result in
            guard let self else { return }
            switch result {
            case .failure:
                Task { @MainActor in self.failed() }   // let boot retry reconnect
            case .success(let message):
                Task { @MainActor in
                    self.connected = true
                    if case .string(let text) = message { self.handle(text) }
                }
                self.receive()   // keep listening
            }
        }
    }

    private func handle(_ text: String) {
        guard let data = text.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let type = obj["type"] as? String else { return }
        switch type {
        case "state":
            if let v = obj["value"] as? String, let s = AppState(rawValue: v) { state = s }
        case "user":
            if let t = obj["text"] as? String, !t.isEmpty { transcript.append(.init(who: "you", text: t)) }
        case "ai":
            if let t = obj["text"] as? String, !t.isEmpty { transcript.append(.init(who: "ai", text: t)) }
        case "tool":
            let name = obj["name"] as? String ?? "?"
            let args = (obj["args"] as? [String: Any]).map { "\($0)" } ?? ""
            tools.insert(.init(name: name, args: args), at: 0)
        case "confirm":
            pendingConfirm = obj["prompt"] as? String
        case "level":
            if let v = obj["value"] as? Double {
                // Smooth toward the new amplitude so the ring flows.
                level = level * 0.4 + CGFloat(v) * 0.6
            }
        case "notice":
            if let t = obj["text"] as? String { transcript.append(.init(who: "sys", text: t)) }
        case "point":
            if let x = obj["x"] as? Double, let y = obj["y"] as? Double {
                pointRequest = (x, y, obj["label"] as? String ?? "")
            }
        default:
            break
        }
        if transcript.count > 200 { transcript.removeFirst(transcript.count - 200) }
        if tools.count > 30 { tools.removeLast(tools.count - 30) }
    }
}
