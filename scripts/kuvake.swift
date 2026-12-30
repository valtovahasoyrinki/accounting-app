// VALTO.fi-ohjelman kuvake: raskas kursiivi V tummansinisellä (#22336B, DESIGN.md --sininen).
// Käyttö: swift scripts/kuvake.swift kuvake.png → iconset (sips) → icns (iconutil) →
// ~/Applications/VALTO.fi.app/Contents/Resources/applet.icns
// osacompile tekee myös Assets.car-oletuskuvakkeen, joka voittaa icns:n: poista Info.plististä
// CFBundleIconName ja siirrä Assets.car pois, sitten codesign --force --sign - ja killall Dock.
import AppKit

let koko = 1024
let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: koko, pixelsHigh: koko,
    bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
    colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
rep.size = NSSize(width: koko, height: koko)
NSGraphicsContext.saveGraphicsState()
NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)

// macOS-kuvakkeen ruudukko: 824 px pyöristetty neliö, kevyt varjo
let pohja = NSRect(x: 100, y: 110, width: 824, height: 824)
let polku = NSBezierPath(roundedRect: pohja, xRadius: 185, yRadius: 185)
let varjo = NSShadow()
varjo.shadowBlurRadius = 20
varjo.shadowOffset = NSSize(width: 0, height: -8)
varjo.shadowColor = NSColor(srgbRed: 0, green: 0, blue: 0, alpha: 0.22)
NSGraphicsContext.saveGraphicsState()
varjo.set()
NSColor.white.setFill()
polku.fill()
NSGraphicsContext.restoreGraphicsState()
NSColor(srgbRed: 0xE3/255, green: 0xE5/255, blue: 0xE8/255, alpha: 1).setStroke()
polku.lineWidth = 3
polku.stroke()

// V: järjestelmäfontti, paino 800 (heavy), kursiivi, väri --sininen #22336B
var fontti = NSFont.systemFont(ofSize: 600, weight: .heavy)
fontti = NSFontManager.shared.convert(fontti, toHaveTrait: .italicFontMask)
let glyfi = fontti.glyph(withName: "V")
let muoto = NSBezierPath()
muoto.move(to: .zero)
muoto.append(withCGGlyph: CGGlyph(glyfi), in: fontti)
let rajat = muoto.bounds
let siirto = AffineTransform(translationByX: pohja.midX - rajat.midX, byY: pohja.midY - rajat.midY)
muoto.transform(using: siirto)
NSColor(srgbRed: 0x22/255, green: 0x33/255, blue: 0x6B/255, alpha: 1).setFill()
muoto.fill()

NSGraphicsContext.restoreGraphicsState()
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
