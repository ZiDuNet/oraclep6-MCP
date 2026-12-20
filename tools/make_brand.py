"""Generate every PrimaPilot logo from assets/brand/source/image-1.svg.

The supplied artwork contains a circular schedule/network mark and a vertical wordmark. Application icons use the
cropped mark only. The window header and banner use a horizontal wordmark whose text is converted to SVG paths.

    .venv/Scripts/python tools/make_brand.py [source.svg]

Requires PySide6-Essentials, Pillow, and IBM Plex Sans Bold, Medium and Regular TTF files. The source is a snapshot of
the artwork supplied by the project owner, so generating the release assets does not depend on a desktop file.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt
from PySide6.QtGui import QFont, QFontDatabase, QFontMetricsF, QGuiApplication, QImage, QPainter, QPainterPath
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parent.parent
BRAND = ROOT / "assets" / "brand"
SOURCE = BRAND / "source" / "image-1.svg"
FONT_NAMES = {700: "IBMPlexSans-Bold.ttf", 500: "IBMPlexSans-Medium.ttf", 400: "IBMPlexSans-Regular.ttf"}
NAVY, BLUE, CYAN, SLATE, MIST = "#174A83", "#1689D5", "#42D5F5", "#55718D", "#B8CCE2"
DESCRIPTOR = "Local MCP server for P6 schedules"
PILLS = ("Runs locally", "Any MCP client", "DCMA 14-point check", "Safe write-back")


def definitions() -> str:
    """The three gradients in the supplied SVG, with stable ids reused by all cropped variants."""
    return """<defs>
<linearGradient id="p6-red" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#F04438"/>
<stop offset="100%" stop-color="#B91C1C"/></linearGradient>
<linearGradient id="p6-navy" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#174A83"/>
<stop offset="100%" stop-color="#092C54"/></linearGradient>
<linearGradient id="p6-cyan" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="#42D5F5"/>
<stop offset="100%" stop-color="#1689D5"/></linearGradient>
</defs>"""


def mark() -> str:
    """The supplied schedule/network mark in a 512 x 512 square, without its small vertical wordmark."""
    return """<g transform="translate(256 256)">
<circle r="238" fill="none" stroke="#D8E3EF" stroke-width="5" opacity="0.8"/>
<circle r="218" fill="none" stroke="#174A83" stroke-width="18"/>
<g fill="url(#p6-navy)">
<rect x="-145" y="-145" width="190" height="34" rx="17"/><rect x="-145" y="-88" width="260" height="34" rx="17"/>
<rect x="-145" y="-31" width="145" height="34" rx="17"/><rect x="-145" y="26" width="220" height="34" rx="17"/>
<rect x="-145" y="83" width="170" height="34" rx="17"/>
</g>
<g fill="#42D5F5">
<rect x="-95" y="-145" width="90" height="34" rx="17"/><rect x="-95" y="-88" width="150" height="34" rx="17"/>
<rect x="-95" y="-31" width="85" height="34" rx="17"/><rect x="-95" y="26" width="125" height="34" rx="17"/>
<rect x="-95" y="83" width="105" height="34" rx="17"/>
</g>
<g fill="none" stroke="url(#p6-cyan)" stroke-width="13" stroke-linecap="round" stroke-linejoin="round">
<path d="M60 -125 L135 -125 L165 -65 L165 35 L115 105"/><path d="M60 -125 L115 -45 L165 -65"/>
<path d="M115 -45 L115 105"/><path d="M115 105 L35 145"/><path d="M165 35 L215 75"/>
</g>
<g fill="#FFFFFF" stroke="#1689D5" stroke-width="10">
<circle cx="60" cy="-125" r="20"/><circle cx="165" cy="-65" r="20"/><circle cx="165" cy="35" r="20"/>
<circle cx="115" cy="105" r="20"/><circle cx="35" cy="145" r="20"/><circle cx="215" cy="75" r="20"/>
</g>
<circle cx="115" cy="-45" r="43" fill="url(#p6-red)"/><circle cx="115" cy="-45" r="17" fill="#FFFFFF"/>
</g>"""


def small_mark() -> str:
    """Keep the supplied shapes, omitting only strokes and nodes too fine to distinguish at 16 pixels."""
    return """<g transform="translate(256 256)">
<circle r="218" fill="none" stroke="#174A83" stroke-width="36"/>
<g fill="#092C54">
<rect x="-145" y="-121" width="260" height="46" rx="23"/><rect x="-145" y="-23" width="220" height="46" rx="23"/>
<rect x="-145" y="75" width="170" height="46" rx="23"/>
</g>
<g fill="#42D5F5">
<rect x="-95" y="-121" width="150" height="46" rx="23"/><rect x="-95" y="-23" width="125" height="46" rx="23"/>
<rect x="-95" y="75" width="105" height="46" rx="23"/>
</g>
<path d="M60 -98 L165 -48 L165 48 L115 105" fill="none" stroke="#1689D5" stroke-width="24"
 stroke-linecap="round" stroke-linejoin="round"/>
<circle cx="115" cy="-45" r="55" fill="#D92D20"/><circle cx="115" cy="-45" r="21" fill="#FFFFFF"/>
<g fill="#FFFFFF" stroke="#1689D5" stroke-width="14"><circle cx="60" cy="-98" r="25"/>
<circle cx="165" cy="48" r="25"/><circle cx="115" cy="105" r="25"/></g>
</g>"""


def svg(width: float, height: float, body: str, title: str = "PrimaPilot") -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width:g} {height:g}" width="{width:g}" '
            f'height="{height:g}" role="img"><title>{title}</title>{body}</svg>\n')


def inline_mark() -> str:
    """A self-contained brand mark for the website and remote pages, generated from the supplied central group."""
    drawing = SOURCE.read_text(encoding="utf-8")
    drawing = drawing[drawing.index('<g transform="translate(512 440)">'):drawing.index("<!-- Product wordmark -->")]
    drawing = drawing.replace("url(#blue)", "url(#p6-red)").replace("url(#navy)", "url(#p6-navy)").replace(
        "url(#cyan)", "url(#p6-cyan)").strip()
    return (definitions() + '<rect width="512" height="512" rx="108" fill="#FFFFFF"/>'
            '<g transform="translate(35.84 35.84) scale(0.86)"><g transform="translate(-452 -380)">'
            + drawing + "</g></g>")


class Type:
    def __init__(self):
        self.family = {}
        candidates = [BRAND / "fonts", Path(__file__).resolve().parent / "fonts"]
        for weight, filename in FONT_NAMES.items():
            path = next((folder / filename for folder in candidates if (folder / filename).is_file()), None)
            if path is None:
                raise SystemExit(f"missing {filename}; see assets/brand/BRAND.md for where to place the OFL fonts")
            font_id = QFontDatabase.addApplicationFont(str(path))
            if font_id < 0:
                raise SystemExit(f"cannot load {path}")
            self.family[weight] = QFontDatabase.applicationFontFamilies(font_id)[0]

    def font(self, weight: int, pixels: float, tracking_em: float = 0.0) -> QFont:
        font = QFont(self.family[weight])
        font.setWeight(QFont.Weight(weight))
        font.setPixelSize(round(pixels))
        font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        if tracking_em:
            font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, tracking_em * pixels)
        return font


def text_path(text: str, font: QFont, x: float, baseline: float) -> str:
    path = QPainterPath()
    path.addText(QPointF(x, baseline), font, text)
    output, index = [], 0

    def number(value: float) -> str:
        return f"{value:.2f}".rstrip("0").rstrip(".")

    while index < path.elementCount():
        element = path.elementAt(index)
        if element.isMoveTo():
            output.append(f"M{number(element.x)} {number(element.y)}")
            index += 1
        elif element.isLineTo():
            output.append(f"L{number(element.x)} {number(element.y)}")
            index += 1
        else:
            control, end = path.elementAt(index + 1), path.elementAt(index + 2)
            output.append(f"C{number(element.x)} {number(element.y)} {number(control.x)} {number(control.y)} "
                          f"{number(end.x)} {number(end.y)}")
            index += 3
    return "".join(output) + "Z"


def text_width(font: QFont, text: str) -> float:
    return QFontMetricsF(font).horizontalAdvance(text)


def wordmark(fonts: Type, x: float, baseline: float, size: float, dark: bool,
             monochrome: str | None = None) -> tuple[str, float]:
    name_color = monochrome or ("#FFFFFF" if dark else NAVY)
    tag_color = monochrome or (CYAN if dark else BLUE)
    large = fonts.font(700, size, -0.03)
    small = fonts.font(500, size * 0.5, -0.01)
    gap = size * 0.22
    second_x = x + text_width(large, "MCP") + gap
    text = (f'<path d="{text_path("MCP", large, x, baseline)}" fill="{name_color}"/>'
            f'<path d="{text_path("for Primavera P6", small, second_x, baseline)}" fill="{tag_color}"/>')
    return text, second_x + text_width(small, "for Primavera P6")


def placed_mark(scale: float, center_x: float, center_y: float, dark: bool = False) -> str:
    circle = f'<circle cx="{center_x:g}" cy="{center_y:g}" r="247" fill="#FFFFFF"/>' if dark else ""
    drawing = mark().replace('<g transform="translate(256 256)">',
                             f'<g transform="translate({center_x:g} {center_y:g}) scale({scale:g})">', 1)
    if dark:
        backing = '<circle r="247" fill="#FFFFFF"/>'
        drawing = drawing.replace('<g fill="url(#p6-navy)">', backing + '<g fill="url(#p6-navy)">', 1)
        return drawing
    return circle + drawing


def mono_mark(color: str) -> str:
    drawing = re.sub(r'(fill|stroke)="(?:url\(#[^)]+\)|#[0-9A-Fa-f]{6})"',
                     lambda match: f'{match.group(1)}="{color}"', definitions() + mark())
    return svg(512, 512, drawing, "PrimaPilot")


def embedded_mark() -> str:
    """The same mark, embedded as SVG text for the remote pages' restrictive no-image-request CSP."""
    drawing = SOURCE.read_text(encoding="utf-8")
    drawing = drawing[drawing.index("<defs>"):drawing.index("<!-- Product wordmark -->")].strip()
    return ('<svg class="mark" viewBox="0 0 512 512" aria-hidden="true">'
            '<rect width="512" height="512" rx="108" fill="#FFFFFF"/>'
            '<g transform="translate(35.84 35.84) scale(0.86)"><g transform="translate(-452 -380)">'
            + drawing + "</g></g></svg>")


def lockup(fonts: Type, dark: bool = False, monochrome: str | None = None) -> str:
    if monochrome:
        mark_svg = mono_mark(monochrome)
        mark_svg = mark_svg[mark_svg.index("<defs>"):mark_svg.rindex("</svg>")]
        mark_svg = f'<g transform="translate(60 60) scale(0.234375) translate(-256 -256)">{mark_svg}</g>'
    else:
        mark_svg = placed_mark(0.234375, 60, 60, dark)
    text, right = wordmark(fonts, 145, 68, 68, dark, monochrome)
    if monochrome is None:
        regular = fonts.font(400, 22)
        color = MIST if dark else SLATE
        text += f'<path d="{text_path(DESCRIPTOR, regular, 146, 104)}" fill="{color}"/>'
        right = max(right, 146 + text_width(regular, DESCRIPTOR))
    return svg(round(right + 12), 120, definitions() + mark_svg + text)


def banner(fonts: Type) -> str:
    text, _ = wordmark(fonts, 300, 142, 76, True)
    regular = fonts.font(400, 22)
    text += f'<path d="{text_path(DESCRIPTOR, regular, 302, 178)}" fill="{MIST}"/>'
    pill_font, x = fonts.font(500, 13.5), 300.5
    for label in PILLS:
        width = text_width(pill_font, label) + 26
        text += (f'<rect x="{x:.2f}" y="201" width="{width:.2f}" height="29" rx="14.5" fill="none" stroke="#315273"/>'
                 f'<path d="{text_path(label, pill_font, x + 13, 220)}" fill="#DCE6F5"/>')
        x += width + 9.5
    return svg(1280, 320, '<rect width="1280" height="320" fill="#092C54"/>' + definitions()
               + placed_mark(0.3515625, 156, 160, True) + text)


def icon(tile: bool, small: bool = False) -> str:
    background = '<rect width="512" height="512" rx="108" fill="#FFFFFF"/>' if tile else ""
    scale, offset = (0.86, 35.84) if tile else (1.0, 0.0)
    drawing = small_mark() if small else mark()
    drawing = drawing.replace('<g transform="translate(256 256)">',
                              f'<g transform="translate({offset:g} {offset:g}) scale({scale:g})">'
                              '<g transform="translate(256 256)">', 1)
    drawing += "</g>"
    return svg(512, 512, definitions() + background + drawing, "PrimaPilot")


def render(svg_text: str, path: Path, height: int, width: int | None = None) -> None:
    renderer = QSvgRenderer(QByteArray(svg_text.encode("utf-8")))
    if not renderer.isValid():
        raise SystemExit(f"invalid SVG for {path}")
    size = renderer.defaultSize()
    width = width or round(size.width() * height / size.height())
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, width, height))
    painter.end()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not image.save(str(path)):
        raise SystemExit(f"cannot write {path}")


def write(relative: str, text: str) -> None:
    path = BRAND / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    print(relative)


def main() -> None:
    source = Path(sys.argv[1]).resolve() if len(sys.argv) == 2 else SOURCE
    if not source.is_file():
        raise SystemExit(f"source SVG not found: {source}")
    (BRAND / "source").mkdir(exist_ok=True)
    (BRAND / "source" / "image-1.svg").write_bytes(source.read_bytes())
    _app = QGuiApplication(sys.argv[:1])
    fonts = Type()
    write("svg/p6mcp-mark.svg", svg(512, 512, definitions() + mark(), "PrimaPilot"))
    write("svg/p6mcp-mark-on-dark.svg", svg(512, 512, definitions() + placed_mark(1.0, 256, 256, True), "PrimaPilot"))
    write("svg/p6mcp-icon.svg", icon(True))
    write("svg/p6mcp-icon-small.svg", icon(True, True))
    write("svg/p6mcp-app-icon.svg", icon(False))
    write("svg/p6mcp-inline.svg", svg(512, 512, inline_mark(), "PrimaPilot"))
    (ROOT / "p6mcp" / "remote" / "brand_mark.svg").write_text(embedded_mark(), encoding="utf-8", newline="\n")
    write("svg/p6mcp-lockup.svg", lockup(fonts))
    write("svg/p6mcp-lockup-on-dark.svg", lockup(fonts, dark=True))
    write("svg/p6mcp-banner.svg", banner(fonts))
    for color in ("black", "white"):
        write(f"svg/p6mcp-mark-{color}.svg", mono_mark(color))
        write(f"svg/p6mcp-lockup-{color}.svg", lockup(fonts, monochrome=color))

    for name, height in (("p6mcp-mark", 64), ("p6mcp-mark-on-dark", 64),
                         ("p6mcp-lockup", 96), ("p6mcp-lockup-on-dark", 96), ("p6mcp-banner", 320)):
        svg_text = (BRAND / "svg" / f"{name}.svg").read_text(encoding="utf-8")
        render(svg_text, BRAND / "png" / f"{name}.png", height)
        render(svg_text, BRAND / "png" / f"{name}@2x.png", height * 2)
    for size in (16, 24, 32, 48, 64, 128, 256, 512, 1024):
        render(icon(True, size <= 24), BRAND / "png" / f"p6mcp-icon-{size}.png", size, size)
    ico_frames = []
    for size in (16, 24, 32, 48, 64, 128, 256):
        image_path = ROOT / "packaging" / "build" / f"brand-{size}.png"
        image_path.parent.mkdir(parents=True, exist_ok=True)
        render(icon(True, size <= 24), image_path, size, size)
        with Image.open(image_path) as frame:
            ico_frames.append(frame.convert("RGBA"))
        image_path.unlink()
    ico_frames[-1].save(BRAND / "ico" / "p6mcp.ico", append_images=ico_frames[:-1],
                        sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])

    site = ROOT / "site"
    (site / "favicon.svg").write_text(icon(True), encoding="utf-8", newline="\n")
    (site / "icon-256.png").write_bytes((BRAND / "png" / "p6mcp-icon-256.png").read_bytes())
    render(icon(True), site / "apple-touch-icon.png", 180, 180)
    (site / "favicon.ico").write_bytes((BRAND / "ico" / "p6mcp.ico").read_bytes())
    og = svg(1200, 630, '<rect width="1200" height="630" fill="#092C54"/>' + definitions()
                + placed_mark(0.625, 280, 315, True)
                + wordmark(fonts, 520, 305, 108, True)[0]
                + f'<path d="{text_path(DESCRIPTOR, fonts.font(400, 30), 524, 365)}" fill="{MIST}"/>',
             "PrimaPilot")
    render(og, site / "assets" / "og.png", 630, 1200)
    print("PNG icons, p6mcp.ico, lockups, marks and banner written")


if __name__ == "__main__":
    main()
