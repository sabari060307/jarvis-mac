// On-screen glow for "Hey Jarvis". Reads simple lines on stdin:
//   state listening|thinking|speaking|hidden    level 0.0-1.0    text <caption>
// It never takes focus or mouse clicks, and quits when stdin closes.
import AppKit
import Carbon.HIToolbox
import SwiftUI

final class Model: ObservableObject {
    @Published var state = "hidden"
    @Published var caption = ""
    @Published var rendering = false
    var target = 0.0
    var level = 0.0
    func smooth() -> Double { level += (target - level) * 0.28; return level }
}

let palette: [Color] = [
    Color(red: 0.16, green: 0.85, blue: 1.0), Color(red: 0.27, green: 0.45, blue: 1.0),
    Color(red: 0.66, green: 0.32, blue: 1.0), Color(red: 1.0, green: 0.33, blue: 0.62),
    Color(red: 1.0, green: 0.62, blue: 0.30), Color(red: 0.16, green: 0.85, blue: 1.0)]

struct Orb: View {
    let t: Double, level: Double, state: String
    var body: some View {
        let busy = state == "thinking"
        let size = 92 * (1 + level * 0.42 + sin(t * (busy ? 5 : 2)) * 0.035)
        ZStack {
            Circle().fill(AngularGradient(colors: palette, center: .center, angle: .degrees(t * 50)))
                .blur(radius: 26 + level * 22).scaleEffect(1.15 + level * 0.35).opacity(0.75)
            Circle().fill(Color.black.opacity(0.82))
            ForEach(0..<5, id: \.self) { i in
                let a = t * (busy ? 3.2 : 1.1 + Double(i) * 0.17) + Double(i) * 1.2566
                let r = size * (0.15 + level * 0.12)
                Ellipse().fill(palette[i])
                    .frame(width: size * (0.62 + level * 0.25), height: size * (0.36 + level * 0.3))
                    .rotationEffect(.radians(a * 0.8)).offset(x: cos(a) * r, y: sin(a * 1.3) * r)
                    .blur(radius: 11).blendMode(.screen)
            }
            Circle().fill(RadialGradient(colors: [.white.opacity(0.55 + level * 0.4), .clear],
                                         center: .center, startRadius: 0, endRadius: size * 0.32))
                .blendMode(.screen)
            Circle().strokeBorder(.white.opacity(0.28), lineWidth: 1)
        }
        .frame(width: size, height: size)
    }
}

struct Root: View {
    @ObservedObject var m: Model
    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 30, paused: !m.rendering)) { ctx in
            let t = ctx.date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy: 10000)
            let level = m.smooth(), on = m.state != "hidden"
            ZStack(alignment: .topTrailing) {
                VStack(alignment: .trailing, spacing: 22) {
                    Orb(t: t, level: level, state: m.state).frame(width: 130, height: 130)
                    if !m.caption.isEmpty {
                        Text(m.caption).font(.system(size: 17, weight: .medium, design: .rounded))
                            .foregroundStyle(.white).multilineTextAlignment(.leading).lineLimit(7)
                            .padding(.horizontal, 20).padding(.vertical, 12)
                            .background(RoundedRectangle(cornerRadius: 24).fill(Color.black.opacity(0.72)))
                            .overlay(RoundedRectangle(cornerRadius: 24).strokeBorder(.white.opacity(0.14)))
                            .frame(maxWidth: 380, alignment: .trailing)
                    }
                }
                .padding(.top, 28).padding(.trailing, 28).scaleEffect(on ? 1 : 0.7, anchor: .topTrailing)
            }
            .opacity(on ? 1 : 0)
            .animation(.spring(duration: 0.45), value: on)
            .animation(.easeOut(duration: 0.2), value: m.caption)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topTrailing).ignoresSafeArea()
    }
}

/// Screen-edge glow: a colour wheel spun by the GPU behind a soft, pre-drawn frame.
final class EdgeGlow: NSView {
    let wheel = CAGradientLayer(), soft = CALayer(), holder = CALayer()
    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        wheel.type = .conic
        wheel.colors = palette.map { NSColor($0).cgColor }
        wheel.startPoint = CGPoint(x: 0.5, y: 0.5); wheel.endPoint = CGPoint(x: 1, y: 0.5)
        holder.addSublayer(wheel); holder.mask = soft; holder.opacity = 0
        layer?.addSublayer(holder)
    }
    required init?(coder: NSCoder) { nil }
    func fit(_ size: NSSize) {
        CATransaction.begin(); CATransaction.setDisableActions(true)
        holder.frame = CGRect(origin: .zero, size: size); soft.frame = holder.bounds
        let d = hypot(size.width, size.height)
        wheel.bounds = CGRect(x: 0, y: 0, width: d, height: d)
        wheel.position = CGPoint(x: size.width / 2, y: size.height / 2)
        soft.contents = Self.frameImage(size)
        CATransaction.commit()
    }
    static func frameImage(_ size: NSSize) -> CGImage? {
        let w = Int(size.width / 2), h = Int(size.height / 2)
        var px = [UInt8](repeating: 0, count: w * h * 4)
        for y in 0..<h { for x in 0..<w {
            let d = Double(min(min(x, w - 1 - x), min(y, h - 1 - y))) * 2
            px[(y * w + x) * 4 + 3] = UInt8(255 * min(1, exp(-d / 17) + (d < 4 ? 0.3 : 0)))
        } }
        return CGContext(data: &px, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4,
                         space: CGColorSpaceCreateDeviceRGB(),
                         bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)?.makeImage()
    }
    func spin(_ seconds: Double) {
        let a = CABasicAnimation(keyPath: "transform.rotation.z")
        a.byValue = -2 * Double.pi; a.duration = seconds; a.repeatCount = .infinity
        wheel.add(a, forKey: "spin")
    }
    func show(_ v: Double) {
        CATransaction.begin(); CATransaction.setAnimationDuration(0.18); holder.opacity = Float(v); CATransaction.commit()
    }
    func stop() { wheel.removeAllAnimations() }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let model = Model()
let panel = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
panel.level = .statusBar
panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
panel.backgroundColor = .clear
panel.isOpaque = false
panel.hasShadow = false
panel.ignoresMouseEvents = true
panel.hidesOnDeactivate = false
let edge = EdgeGlow(frame: .zero)
let host = NSHostingView(rootView: Root(m: model))
let container = NSView()
container.addSubview(edge); container.addSubview(host)
panel.contentView = container

/// Orb and captions sit in the top right corner, just below the menu bar.
func layout(_ screen: NSScreen) {
    let f = screen.frame, menuBar = f.maxY - screen.visibleFrame.maxY
    panel.setFrame(f, display: true)
    edge.frame = container.bounds; edge.fit(f.size)
    host.frame = NSRect(x: f.width - 440, y: f.height - menuBar - 440, width: 440, height: 440)
}

@MainActor func apply(_ line: String) {
    let parts = line.split(separator: " ", maxSplits: 1).map(String.init)
    let value = parts.count > 1 ? parts[1] : ""
    switch parts.first {
    case "level": model.target = min(1, max(0, Double(value) ?? 0)); if model.state != "hidden" { edge.show(0.5 + model.target * 0.5) }
    case "text": model.caption = value
    case "state":
        if value == "hidden" {
            model.state = value; model.target = 0; edge.show(0)
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) { MainActor.assumeIsolated {
                if model.state == "hidden" { model.rendering = false; model.caption = ""; edge.stop(); panel.orderOut(nil) }
            } }
        } else {
            if !panel.isVisible {
                let mouse = NSEvent.mouseLocation
                let screen = NSScreen.screens.first { $0.frame.contains(mouse) } ?? NSScreen.main
                if let screen { layout(screen) }
                panel.orderFrontRegardless()
            }
            model.rendering = true; model.state = value
            edge.spin(value == "thinking" ? 2.5 : 7); edge.show(0.6)
            if value == "thinking" { model.target = 0.12 }
        }
    case "snapshot":                     // development aid: saves only this overlay, never the screen
        if let png = ImageRenderer(content: Root(m: model).frame(width: 440, height: 440).background(Color(white: 0.25))).nsImage?.tiffRepresentation {
            try? NSBitmapImageRep(data: png)?.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: value))
        }
    default: break
    }
}

Thread.detachNewThread {
    while let line = readLine() { DispatchQueue.main.async { MainActor.assumeIsolated { apply(line) } } }
    DispatchQueue.main.async { NSApp.terminate(nil) }
}
// Control+Option+J calls Jarvis from any app. This needs no special permission.
func report(_ line: String) { print(line); fflush(stdout) }
var pressed = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
InstallEventHandler(GetApplicationEventTarget(), { _, _, _ in report("hotkey"); return noErr }, 1, &pressed, nil, nil)
var hotKey: EventHotKeyRef?
let status = RegisterEventHotKey(UInt32(kVK_ANSI_J), UInt32(controlKey | optionKey),
                                 EventHotKeyID(signature: 0x4A525653, id: 1), GetApplicationEventTarget(), 0, &hotKey)
report(status == noErr ? "hotkey-ready" : "hotkey-unavailable")
app.run()
