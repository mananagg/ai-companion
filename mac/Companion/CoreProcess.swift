import Foundation
import Combine

/// Launches and supervises the Python core so the user never touches a
/// terminal. Finds the project's venv python + run.py, runs `--ui`, and
/// logs to ~/.ai-companion/core.log. Voice stays primary; this just removes
/// the manual launch step.
@MainActor
final class CoreProcess: ObservableObject {
    @Published var running = false
    @Published var status = "starting core…"

    private var task: Process?

    /// Project root: COMPANION_ROOT env var, else the default checkout path.
    private var projectRoot: URL {
        if let p = ProcessInfo.processInfo.environment["COMPANION_ROOT"] {
            return URL(fileURLWithPath: p)
        }
        return URL(fileURLWithPath: NSHomeDirectory())
            .appendingPathComponent("EGO/ai-companion")
    }

    func start() {
        guard task == nil else { return }
        let python = projectRoot.appendingPathComponent(".venv/bin/python")
        let runPy = projectRoot.appendingPathComponent("run.py")
        guard FileManager.default.fileExists(atPath: python.path),
              FileManager.default.fileExists(atPath: runPy.path) else {
            status = "core not found at \(projectRoot.path) — set COMPANION_ROOT"
            return
        }

        let p = Process()
        p.executableURL = python
        p.arguments = [runPy.path, "--ui"]
        p.currentDirectoryURL = projectRoot

        // Logs to a file (no self-capturing pipe handler → no concurrency
        // warnings, and the log survives for debugging).
        let logURL = URL(fileURLWithPath: NSHomeDirectory())
            .appendingPathComponent(".ai-companion/core.log")
        FileManager.default.createFile(atPath: logURL.path, contents: nil)
        if let handle = try? FileHandle(forWritingTo: logURL) {
            p.standardOutput = handle
            p.standardError = handle
        }

        p.terminationHandler = { _ in
            Task { @MainActor [weak self] in
                self?.running = false
                self?.task = nil
                self?.status = "core stopped"
            }
        }

        do {
            try p.run()
            task = p
            running = true
            status = "core running"
        } catch {
            status = "failed to launch core: \(error.localizedDescription)"
        }
    }

    func stop() {
        task?.terminate()
        task = nil
        running = false
    }
}
