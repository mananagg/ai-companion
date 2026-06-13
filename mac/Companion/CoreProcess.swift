import Foundation

/// Launches and supervises the Python core so the user never touches a
/// terminal. Finds the project's venv python + run.py, runs `--ui`, and
/// streams its logs. Voice stays primary; this just removes the manual step.
@MainActor
final class CoreProcess: ObservableObject {
    @Published var running = false
    @Published var lastLog = ""

    private var task: Process?

    /// Project root: configurable via the COMPANION_ROOT env var, else the
    /// default checkout path. (Packaging step later bundles the core inside
    /// the app and drops this lookup.)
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
            lastLog = "Core not found at \(projectRoot.path). Set COMPANION_ROOT."
            return
        }

        let p = Process()
        p.executableURL = python
        p.arguments = [runPy.path, "--ui"]
        p.currentDirectoryURL = projectRoot

        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        pipe.fileHandleForReading.readabilityHandler = { [weak self] h in
            let data = h.availableData
            guard !data.isEmpty, let s = String(data: data, encoding: .utf8) else { return }
            Task { @MainActor in self?.lastLog = s.trimmingCharacters(in: .whitespacesAndNewlines) }
        }
        p.terminationHandler = { [weak self] _ in
            Task { @MainActor in self?.running = false; self?.task = nil }
        }

        do {
            try p.run()
            task = p
            running = true
        } catch {
            lastLog = "Failed to launch core: \(error.localizedDescription)"
        }
    }

    func stop() {
        task?.terminate()
        task = nil
        running = false
    }
}
