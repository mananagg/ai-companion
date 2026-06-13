import SwiftUI

struct ContentView: View {
    @StateObject private var bridge = BridgeClient()
    @StateObject private var core = CoreProcess()
    @State private var draft = ""

    var body: some View {
        HStack(spacing: 0) {
            // Left: ambient presence + state.
            VStack(spacing: 24) {
                OrbView(state: bridge.state)
                Text(bridge.state.rawValue.capitalized)
                    .font(.system(.title3, design: .rounded))
                    .foregroundStyle(.secondary)
                Circle()
                    .fill(bridge.connected ? .green : .red)
                    .frame(width: 8, height: 8)
                    .help(bridge.connected ? "Connected to core" : "Disconnected")
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(.ultraThinMaterial)

            Divider()

            // Right: transcript + tool activity + keyboard fallback.
            VStack(spacing: 0) {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 12) {
                            ForEach(bridge.transcript) { line in
                                bubble(line).id(line.id)
                            }
                        }
                        .padding()
                    }
                    .onChange(of: bridge.transcript.count) { _, _ in
                        if let last = bridge.transcript.last {
                            withAnimation { proxy.scrollTo(last.id, anchor: .bottom) }
                        }
                    }
                }

                if !bridge.tools.isEmpty {
                    Divider()
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            ForEach(bridge.tools.prefix(8)) { t in
                                Label(t.name, systemImage: "wrench.and.screwdriver")
                                    .font(.caption2)
                                    .padding(.horizontal, 8).padding(.vertical, 4)
                                    .background(.quaternary, in: Capsule())
                            }
                        }.padding(.horizontal)
                    }
                    .frame(height: 36)
                }

                Divider()
                HStack {
                    TextField("Type instead of talking…", text: $draft)
                        .textFieldStyle(.plain)
                        .onSubmit(sendDraft)
                    Button("Send", action: sendDraft).disabled(draft.isEmpty)
                }
                .padding(10)
            }
            .frame(minWidth: 360)
        }
        .frame(minWidth: 720, minHeight: 480)
        .overlay(alignment: .bottom) { confirmBar }
        .onAppear(perform: boot)
        .onDisappear { core.stop() }
    }

    /// Launch the core, then connect once the bridge is up (retry until then).
    private func boot() {
        core.start()
        connectWhenReady(attempt: 0)
    }

    private func connectWhenReady(attempt: Int) {
        bridge.connect()
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.0) {
            if !bridge.connected && attempt < 20 {
                connectWhenReady(attempt: attempt + 1)
            }
        }
    }

    private func sendDraft() {
        let t = draft.trimmingCharacters(in: .whitespaces)
        guard !t.isEmpty else { return }
        bridge.say(t)
        draft = ""
    }

    @ViewBuilder private func bubble(_ line: BridgeClient.Line) -> some View {
        let isAI = line.who == "ai"
        HStack {
            if isAI { Spacer(minLength: 40) }
            Text(line.text)
                .padding(10)
                .background(isAI ? Color.accentColor.opacity(0.18) : Color.gray.opacity(0.15),
                            in: RoundedRectangle(cornerRadius: 12))
                .frame(maxWidth: 320, alignment: isAI ? .trailing : .leading)
            if !isAI { Spacer(minLength: 40) }
        }
    }

    @ViewBuilder private var confirmBar: some View {
        if let prompt = bridge.pendingConfirm {
            HStack(spacing: 12) {
                Image(systemName: "exclamationmark.shield")
                Text(prompt).lineLimit(2)
                Spacer()
                Button("No")  { bridge.confirm(false) }.keyboardShortcut(.cancelAction)
                Button("Yes") { bridge.confirm(true)  }.keyboardShortcut(.defaultAction)
            }
            .padding()
            .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 14))
            .padding()
            .transition(.move(edge: .bottom))
        }
    }
}

#Preview { ContentView() }
