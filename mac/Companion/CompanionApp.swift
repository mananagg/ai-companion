import SwiftUI

@main
struct CompanionApp: App {
    var body: some Scene {
        WindowGroup("Companion") {
            ContentView()
        }
        .windowStyle(.hiddenTitleBar)
        .defaultSize(width: 820, height: 540)
    }
}
