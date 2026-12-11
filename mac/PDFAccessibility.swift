// "PDF Accessibility" launcher for the Mac, with a menu bar icon that shows whether the tool is running.
//
// Clicking the app starts the tool if it isn't running (run-server.sh), opens the sign-in page in the
// browser, and then stays in the menu bar. The icon is solid with a green dot while the tool answers,
// and faded with an empty circle when it doesn't. Its menu can open, start, or stop the tool.
// Ollama (the AI model) is never started or stopped here.
//
// Build and install with mac/install-launcher.sh (needs Xcode or the Command Line Tools).

import AppKit

let port = 8000
let healthURL = URL(string: "http://127.0.0.1:\(port)/healthz")!
let openURL = URL(string: "http://localhost:\(port)")!
let repoDir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("pdfaccessibilitytool")
// Matches the uvicorn command in run-server.sh (and start-mac.command), and nothing else.
let serverPattern = "uvicorn webapp.main:app --host 127.0.0.1 --port \(port)"

enum ToolState { case unknown, starting, running, stopping, stopped }

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private var statusItem: NSStatusItem!
    private var state: ToolState = .unknown
    private var timer: Timer?
    private var openWhenRunning = false
    private var busyUntil = Date.distantPast   // while starting or stopping, don't flip the icon too early

    func applicationDidFinishLaunching(_ notification: Notification) {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        let menu = NSMenu()
        menu.delegate = self
        menu.autoenablesItems = false
        statusItem.menu = menu
        updateIcon()

        timer = Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { [weak self] _ in self?.checkNow() }
        // Same as the old launcher: start the tool if needed, then open it in the browser.
        isToolAnswering { [weak self] up in
            guard let self else { return }
            if up {
                self.setState(.running)
                NSWorkspace.shared.open(openURL)
            } else {
                self.startTool(openAfter: true)
            }
        }
    }

    // Clicking the app again (Dock, Launchpad, Applications) while it's already open.
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if state == .running { NSWorkspace.shared.open(openURL) } else { startTool(openAfter: true) }
        return false
    }

    // MARK: Checking

    func isToolAnswering(_ done: @escaping (Bool) -> Void) {
        var request = URLRequest(url: healthURL)
        request.timeoutInterval = 3
        request.cachePolicy = .reloadIgnoringLocalCacheData
        URLSession.shared.dataTask(with: request) { _, response, error in
            let ok = error == nil && (response as? HTTPURLResponse)?.statusCode == 200
            DispatchQueue.main.async { done(ok) }
        }.resume()
    }

    func checkNow() {
        isToolAnswering { [weak self] up in
            guard let self else { return }
            if up {
                if self.state == .stopping && Date() < self.busyUntil { return }
                self.setState(.running)
                if self.openWhenRunning {
                    self.openWhenRunning = false
                    NSWorkspace.shared.open(openURL)
                }
            } else {
                if self.state == .starting && Date() < self.busyUntil { return }
                if self.state == .starting { self.openWhenRunning = false; self.showStartProblem() }
                self.setState(.stopped)
            }
        }
    }

    func setState(_ newState: ToolState) {
        guard newState != state else { return }
        state = newState
        if newState == .running || newState == .stopped { busyUntil = .distantPast }
        updateIcon()
    }

    // MARK: Icon

    func updateIcon() {
        guard let button = statusItem.button else { return }
        let st = state
        let symbol = NSImage(systemSymbolName: "accessibility", accessibilityDescription: nil)
            ?? NSImage(systemSymbolName: "doc.text", accessibilityDescription: nil)!
        let config = NSImage.SymbolConfiguration(pointSize: 14, weight: .regular)
        let glyph = symbol.withSymbolConfiguration(config) ?? symbol
        let size = NSSize(width: 22, height: 18)
        // Drawn on demand so the colors follow light and dark menu bars.
        let image = NSImage(size: size, flipped: false) { _ in
            let faded = (st != .running)
            let glyphRect = NSRect(x: 0, y: 1, width: 16, height: 16)
            let tinted = NSImage(size: glyphRect.size, flipped: false) { r in
                glyph.draw(in: r)
                (faded ? NSColor.labelColor.withAlphaComponent(0.45) : NSColor.labelColor).set()
                r.fill(using: .sourceAtop)
                return true
            }
            tinted.draw(in: glyphRect)
            let dot = NSRect(x: 14, y: 1, width: 7.5, height: 7.5)
            let path = NSBezierPath(ovalIn: dot)
            switch st {
            case .running:
                NSColor.systemGreen.setFill(); path.fill()
            case .starting, .stopping:
                NSColor.systemYellow.setFill(); path.fill()
            default:
                NSColor.labelColor.withAlphaComponent(0.6).setStroke()
                path.lineWidth = 1.2; path.stroke()
            }
            return true
        }
        image.isTemplate = false
        button.image = image
        button.toolTip = "PDF Accessibility Tool: \(stateWords())"
        button.setAccessibilityLabel("PDF Accessibility Tool, \(stateWords())")
    }

    func stateWords() -> String {
        switch state {
        case .running: return "Running"
        case .starting: return "Starting"
        case .stopping: return "Stopping"
        case .stopped: return "Stopped"
        case .unknown: return "Checking"
        }
    }

    // MARK: Menu

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        let header: String
        switch state {
        case .running: header = "The PDF Accessibility Tool Is Running"
        case .starting: header = "The PDF Accessibility Tool Is Starting…"
        case .stopping: header = "The PDF Accessibility Tool Is Stopping…"
        case .stopped: header = "The PDF Accessibility Tool Is Stopped"
        case .unknown: header = "Checking the PDF Accessibility Tool…"
        }
        let headerItem = NSMenuItem(title: header, action: nil, keyEquivalent: "")
        headerItem.isEnabled = false
        menu.addItem(headerItem)
        menu.addItem(.separator())

        let open = NSMenuItem(title: "Open the Tool in the Browser", action: #selector(openTool), keyEquivalent: "o")
        open.target = self
        open.isEnabled = (state == .running)
        menu.addItem(open)

        if state == .running || state == .stopping {
            let stop = NSMenuItem(title: "Stop the Tool…", action: #selector(confirmStop), keyEquivalent: "")
            stop.target = self
            stop.isEnabled = (state == .running)
            menu.addItem(stop)
        } else {
            let start = NSMenuItem(title: "Start the Tool", action: #selector(startFromMenu), keyEquivalent: "")
            start.target = self
            start.isEnabled = (state == .stopped || state == .unknown)
            menu.addItem(start)
        }

        menu.addItem(.separator())
        let quit = NSMenuItem(title: "Hide This Icon (the Tool Keeps Running)", action: #selector(quitIcon), keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)
    }

    @objc func openTool() { NSWorkspace.shared.open(openURL) }

    @objc func startFromMenu() { startTool(openAfter: true) }

    @objc func quitIcon() { NSApp.terminate(nil) }

    // MARK: Start and stop

    func startTool(openAfter: Bool) {
        if state == .starting { openWhenRunning = openWhenRunning || openAfter; return }
        let script = repoDir.appendingPathComponent("run-server.sh").path
        guard FileManager.default.isExecutableFile(atPath: script) else {
            alert("The Tool Could Not Start",
                  "The start script was not found at \(script).")
            setState(.stopped)
            return
        }
        openWhenRunning = openAfter
        busyUntil = Date().addingTimeInterval(45)
        setState(.starting)
        // Same command the old launcher used: detached, so the tool keeps running if this icon quits.
        run("/bin/zsh", ["-c", "nohup \(shellQuote(script)) >/dev/null 2>&1 &"])
        // Check more often than every 5 seconds while it starts up.
        for delay in stride(from: 1.0, through: 44.0, by: 1.0) {
            DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
                if self?.state == .starting { self?.checkNow() }
            }
        }
    }

    @objc func confirmStop() {
        let a = NSAlert()
        a.messageText = "Stop the PDF Accessibility Tool?"
        a.informativeText = "Nobody, including colleagues using the shared link, will be able to use the tool until you start it again. Documents that are being processed will go back in line and continue when the tool starts again."
        a.addButton(withTitle: "Stop the Tool")
        a.addButton(withTitle: "Cancel")
        NSApp.activate(ignoringOtherApps: true)
        guard a.runModal() == .alertFirstButtonReturn else { return }
        busyUntil = Date().addingTimeInterval(15)
        setState(.stopping)
        // Stops the uvicorn server and the caffeinate wrapper that keeps the Mac awake for it.
        run("/usr/bin/pkill", ["-TERM", "-f", serverPattern])
        for delay in [1.0, 2.0, 3.0, 5.0, 8.0, 12.0, 16.0] {
            DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in self?.checkNow() }
        }
    }

    func showStartProblem() {
        alert("The Tool Did Not Start",
              "It did not answer within 45 seconds. The details are in the file data-server.log in the pdfaccessibilitytool folder in your home folder.")
    }

    func alert(_ title: String, _ text: String) {
        let a = NSAlert()
        a.messageText = title
        a.informativeText = text
        NSApp.activate(ignoringOtherApps: true)
        a.runModal()
    }

    func run(_ path: String, _ args: [String]) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: path)
        p.arguments = args
        p.currentDirectoryURL = repoDir
        try? p.run()
    }

    func shellQuote(_ s: String) -> String { "'" + s.replacingOccurrences(of: "'", with: "'\\''") + "'" }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)   // menu bar only, no Dock icon
app.run()
