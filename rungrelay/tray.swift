// RungRelay menu bar companion (macOS, AppKit). Written from scratch for RungRelay.
// Compiled at runtime by `rungrelay tray` with the system swiftc.
// It reads live state from the local RungRelay console API (127.0.0.1 only):
//   RUNGRELAY_URL   e.g. http://127.0.0.1:8787/
//   RUNGRELAY_TOKEN per-process token for POST /api/mode and /api/refresh
//
// Approved look:
//   normal:   brand-coloured number + same-colour lowercase subscript badge, nothing else
//   cooldown: small red dot + brand-coloured countdown + subscript (45m | 1:20 | 2d4h)
import AppKit

let env = ProcessInfo.processInfo.environment
let baseURL = URL(string: env["RUNGRELAY_URL"] ?? "http://127.0.0.1:8787/")!
let token = env["RUNGRELAY_TOKEN"] ?? ""
let modes: [(String, String)] = [("priority", "Priority 1\u{2192}N"), ("round-robin", "Round-Robin"),
                                 ("balanced", "Balanced")]

func color(_ hex: String) -> NSColor {
    var v: UInt64 = 0
    Scanner(string: hex.replacingOccurrences(of: "#", with: "")).scanHexInt64(&v)
    return NSColor(srgbRed: CGFloat((v >> 16) & 0xFF) / 255, green: CGFloat((v >> 8) & 0xFF) / 255,
                   blue: CGFloat(v & 0xFF) / 255, alpha: 1)
}

func countdown(_ s: Double) -> String {
    let sec = max(0, Int(s.rounded(.up)))
    if sec < 3600 { return sec == 0 ? "0m" : "\(max(1, (sec + 59) / 60))m" }
    if sec < 86400 { return "\(sec / 3600):" + String(format: "%02d", sec % 3600 / 60) }
    return "\(sec / 86400)d\(sec % 86400 / 3600)h"
}

final class Relay: NSObject, NSMenuDelegate {
    let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    var status: [String: Any] = [:]
    var fetchedAt = Date()
    var timer: Timer?

    func start() {
        item.button?.toolTip = "RungRelay"
        item.button?.title = "RR"
        let menu = NSMenu()
        menu.delegate = self
        item.menu = menu
        poll()
        timer = Timer.scheduledTimer(withTimeInterval: 2.0, repeats: true) { [weak self] _ in
            if getppid() == 1 { exit(0) }  // launcher is gone: never linger as an orphan
            self?.poll()
        }
    }

    func poll() {
        var req = URLRequest(url: baseURL.appendingPathComponent("api/status"))
        req.timeoutInterval = 3
        URLSession.shared.dataTask(with: req) { data, _, _ in
            let obj = data.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
            DispatchQueue.main.async {
                if let obj = obj { self.status = obj; self.fetchedAt = Date() } else { self.status = [:] }
                self.render()
            }
        }.resume()
    }

    // Menu bar title: one segment per rung, built from the server's `tray` model.
    func render() {
        guard let segs = status["tray"] as? [[String: Any]] else {
            item.button?.attributedTitle = NSAttributedString(string: "RR \u{2013}", attributes: [
                .font: NSFont.menuBarFont(ofSize: 0), .foregroundColor: NSColor.secondaryLabelColor])
            item.button?.toolTip = "RungRelay console not reachable"
            return
        }
        let size = NSFont.systemFontSize(for: .regular)
        let num = NSFont.monospacedDigitSystemFont(ofSize: size, weight: .medium)
        let sub = NSFont.systemFont(ofSize: size * 0.66, weight: .semibold)
        let dotFont = NSFont.systemFont(ofSize: size * 0.6, weight: .regular)
        let out = NSMutableAttributedString()
        for (i, s) in segs.enumerated() {
            if i > 0 { out.append(NSAttributedString(string: "  ", attributes: [.font: num])) }
            var c = color(s["color"] as? String ?? "#A78BFA")
            if s["dim"] as? Bool == true { c = c.withAlphaComponent(0.45) }
            if s["dot"] as? Bool == true {
                out.append(NSAttributedString(string: "\u{25CF}\u{2009}", attributes: [
                    .font: dotFont, .foregroundColor: NSColor.systemRed, .baselineOffset: 1.5]))
            }
            out.append(NSAttributedString(string: s["text"] as? String ?? "", attributes: [
                .font: num, .foregroundColor: c]))
            if let b = s["badge"] as? String, !b.isEmpty {
                out.append(NSAttributedString(string: b, attributes: [
                    .font: sub, .foregroundColor: c, .baselineOffset: -2.5]))
            }
        }
        if segs.isEmpty {
            out.append(NSAttributedString(string: "RR", attributes: [.font: num]))
        }
        item.button?.attributedTitle = out
        item.button?.toolTip = "RungRelay \u{00B7} " + (status["tray_text"] as? String ?? "")
        if let path = env["RUNGRELAY_TRAY_SNAPSHOT"] { snapshot(out, path) }
    }

    // Debug/marketing aid: draw the exact status-item title onto a menu-bar strip and exit.
    func snapshot(_ title: NSAttributedString, _ path: String) {
        let dark = env["RUNGRELAY_TRAY_SNAPSHOT_DARK"] != nil
        let scale: CGFloat = 2, h: CGFloat = 24, pad: CGFloat = 12
        let w = ceil(title.size().width) + pad * 2
        guard let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(w * scale),
                                         pixelsHigh: Int(h * scale), bitsPerSample: 8, samplesPerPixel: 4,
                                         hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                                         bytesPerRow: 0, bitsPerPixel: 0) else { exit(1) }
        rep.size = NSSize(width: w, height: h)
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
        (dark ? NSColor(white: 0.12, alpha: 1) : NSColor(white: 0.97, alpha: 1)).setFill()
        NSBezierPath(rect: NSRect(x: 0, y: 0, width: w, height: h)).fill()
        title.draw(at: NSPoint(x: pad, y: (h - title.size().height) / 2))
        NSGraphicsContext.restoreGraphicsState()
        try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path))
        exit(0)
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        let mode = status["mode"] as? String ?? "priority"
        let label = modes.first { $0.0 == mode }?.1 ?? mode
        let head = NSMenuItem(title: "RungRelay \u{00B7} \(label)", action: nil, keyEquivalent: "")
        head.isEnabled = false
        menu.addItem(head)
        let rungs = status["rungs"] as? [[String: Any]] ?? []
        if rungs.isEmpty {
            let none = NSMenuItem(title: status.isEmpty ? "Console not reachable" : "No rungs configured",
                                  action: nil, keyEquivalent: "")
            none.isEnabled = false
            menu.addItem(none)
        }
        let now = (status["now"] as? Double ?? Date().timeIntervalSince1970) + Date().timeIntervalSince(fetchedAt)
        let active = status["active"] as? String
        for r in rungs {
            let name = r["name"] as? String ?? "?"
            let rank = r["rank"] as? Int ?? 0
            let email = (r["email"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? (r["type"] as? String ?? "")
            let c = color(r["color"] as? String ?? "#A78BFA")
            let title = NSMutableAttributedString(string: "#\(rank)  ", attributes: [
                .font: NSFont.monospacedDigitSystemFont(ofSize: 13, weight: .regular),
                .foregroundColor: NSColor.secondaryLabelColor])
            title.append(NSAttributedString(string: name, attributes: [
                .font: NSFont.systemFont(ofSize: 13, weight: .semibold), .foregroundColor: NSColor.labelColor]))
            if let b = r["badge"] as? String, !b.isEmpty {
                title.append(NSAttributedString(string: b, attributes: [
                    .font: NSFont.systemFont(ofSize: 9, weight: .semibold), .foregroundColor: c, .baselineOffset: -2]))
            }
            title.append(NSAttributedString(string: "   " + email, attributes: [
                .font: NSFont.systemFont(ofSize: 12), .foregroundColor: NSColor.secondaryLabelColor]))
            title.append(NSAttributedString(string: "\n" + detail(r, now), attributes: [
                .font: NSFont.monospacedDigitSystemFont(ofSize: 11, weight: .regular),
                .foregroundColor: (r["status"] as? String) == "cooldown" ? NSColor.systemRed : NSColor.secondaryLabelColor]))
            let mi = NSMenuItem(title: name, action: #selector(openConsole), keyEquivalent: "")
            mi.target = self
            mi.attributedTitle = title
            mi.state = name == active ? .on : .off
            menu.addItem(mi)
        }
        menu.addItem(.separator())
        let mh = NSMenuItem(title: "Routing Mode", action: nil, keyEquivalent: "")
        mh.isEnabled = false
        menu.addItem(mh)
        for (key, text) in modes {
            let mi = NSMenuItem(title: text, action: #selector(setMode(_:)), keyEquivalent: "")
            mi.target = self
            mi.representedObject = key
            mi.state = key == mode ? .on : .off
            menu.addItem(mi)
        }
        menu.addItem(.separator())
        let refresh = NSMenuItem(title: "Refresh Usage", action: #selector(refreshUsage), keyEquivalent: "r")
        refresh.target = self
        menu.addItem(refresh)
        let open = NSMenuItem(title: "Open Console", action: #selector(openConsole), keyEquivalent: "o")
        open.target = self
        menu.addItem(open)
        let quit = NSMenuItem(title: "Quit Menu Bar Companion", action: #selector(quit), keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)
    }

    func detail(_ r: [String: Any], _ now: Double) -> String {
        let st = r["status"] as? String ?? ""
        if st == "cooldown", let until = r["limited_until"] as? Double, until > now {
            return "\u{25CF} cooldown \u{00B7} resets in " + countdown(until - now)
        }
        if st == "disabled" { return "disabled" }
        if st == "unconfigured" { return "not set up" }
        let usage = r["usage"] as? [String: Any] ?? [:]
        var parts: [String] = []
        for w in ["5h", "7d"] {
            if let win = usage[w] as? [String: Any], let used = win["used"] as? Double {
                var p = "\(w) \(Int((100 - used).rounded()))% left"
                if let reset = win["resets_at"] as? Double { p += " (\(countdown(reset - now)))" }
                parts.append(p)
            }
        }
        if let credit = usage["credit"] as? Double { parts.append(String(format: "balance %.2f", credit)) }
        let note = (r["usage_note"] as? String).flatMap { $0.isEmpty ? nil : $0 }
        if parts.isEmpty {
            let calls = r["calls_5h"] as? Int ?? 0
            return (r["type"] as? String == "ollama" ? "local \u{00B7} no quota" : "5h/7d usage unavailable")
                + (note.map { " (\($0))" } ?? "") + " \u{00B7} \(calls) calls in 5h"
        }
        return parts.joined(separator: "  \u{00B7}  ") + (note.map { "  \u{00B7}  " + $0 } ?? "")
    }

    @objc func setMode(_ sender: NSMenuItem) {
        guard let key = sender.representedObject as? String else { return }
        post("api/mode", ["mode": key])
    }

    @objc func refreshUsage() { post("api/refresh", [:]) }

    func post(_ path: String, _ body: [String: Any]) {
        var req = URLRequest(url: baseURL.appendingPathComponent(path))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue(token, forHTTPHeaderField: "X-RungRelay-Token")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        URLSession.shared.dataTask(with: req) { _, _, _ in
            DispatchQueue.main.async { self.poll() }
        }.resume()
    }

    @objc func openConsole() { NSWorkspace.shared.open(baseURL) }
    @objc func quit() { NSApp.terminate(nil) }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let relay = Relay()
relay.start()
signal(SIGTERM) { _ in exit(0) }
app.run()
