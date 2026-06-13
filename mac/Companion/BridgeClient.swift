import Foundation
import Combine

/// Connects to the Python core's WebSocket bridge and decodes events.
/// Thin adapter — all intelligence lives in the portable core.
@MainActor
final class BridgeClient: ObservableObject {
    enum AppState: String { case idle, listening, thinking, speaking }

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

    private var task: URLSessionWebSocketTask?
    private let url: URL

    init(host: String = "127.0.0.1", port: Int = 8765) {
        self.url = URL(string: "ws://\(host):\(port)")!
    }

    func connect() {
        let t = URLSession.shared.webSocketTask(with: url)
        self.task = t
        t.resume()
        connected = true
        receive()
    }

    func disconnect() {
        task?.cancel(with: .goingAway, reason: nil)
        connected = false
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
                Task { @MainActor in self.connected = false }
            case .success(let message):
                if case .string(let text) = message {
                    Task { @MainActor in self.handle(text) }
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
        default:
            break
        }
        if transcript.count > 200 { transcript.removeFirst(transcript.count - 200) }
        if tools.count > 30 { tools.removeLast(tools.count - 30) }
    }
}
