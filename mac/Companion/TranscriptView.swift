import SwiftUI

/// Testing transcript — what you said, what MYRA replied, and tool calls.
/// Toggled by clicking the ring; hidden by default so end users never see it.
struct TranscriptView: View {
    @ObservedObject var bridge: BridgeClient

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Circle().fill(bridge.connected ? .green : .red).frame(width: 7, height: 7)
                Text("MYRA · \(bridge.state.rawValue)")
                    .font(.system(.caption, design: .rounded)).foregroundStyle(.secondary)
                Spacer()
            }
            .padding(8)

            Divider()

            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 8) {
                        ForEach(bridge.transcript) { line in
                            HStack(alignment: .top, spacing: 6) {
                                Text(line.who == "ai" ? "myra" : line.who == "sys" ? "·" : "you")
                                    .font(.system(.caption2, design: .monospaced))
                                    .foregroundStyle(line.who == "ai" ? Color.orange : .secondary)
                                    .frame(width: 34, alignment: .leading)
                                Text(line.text).font(.callout)
                                    .foregroundStyle(line.who == "sys" ? .secondary : .primary)
                                    .italic(line.who == "sys")
                                    .textSelection(.enabled)
                            }
                            .id(line.id)
                        }
                    }
                    .padding(8)
                }
                .onChange(of: bridge.transcript.count) { _, _ in
                    if let last = bridge.transcript.last {
                        withAnimation { proxy.scrollTo(last.id, anchor: .bottom) }
                    }
                }
            }

            if let p = bridge.pendingConfirm {
                Divider()
                HStack {
                    Image(systemName: "exclamationmark.shield").foregroundStyle(.orange)
                    Text(p).font(.caption).lineLimit(2)
                    Spacer()
                    Button("No") { bridge.confirm(false) }
                    Button("Yes") { bridge.confirm(true) }
                }.padding(8)
            }

            if !bridge.tools.isEmpty {
                Divider()
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(bridge.tools.prefix(8)) { t in
                            Text(t.name).font(.caption2)
                                .padding(.horizontal, 7).padding(.vertical, 3)
                                .background(.quaternary, in: Capsule())
                        }
                    }.padding(.horizontal, 8)
                }.frame(height: 30)
            }
        }
        .frame(width: 320, height: 380)
        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 14))
    }
}
