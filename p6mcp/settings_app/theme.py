"""Visual system for the desktop workspace.

The palette deliberately stays separate from the controls' behaviour. Windows high contrast uses the system
palette exclusively, so no application colours are installed in that mode. Otherwise the workspace is always
light: it never follows a dark Windows theme.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QWidget

from p6mcp.settings_app import a11y

ACCENT = "#176b9d"
ACCENT_DARK = "#12527c"
INK = "#172b3d"
MUTED = "#5c6f7f"
BORDER = "#dde5eb"
CANVAS = "#f5f7fa"
WHITE = "#ffffff"
NAVY = "#142c40"


def force_light_mode(app: QApplication) -> None:
    """Keep the workspace light whatever Windows is set to: ask Qt for the Light colour scheme instead of
    following the system, so the Windows 11 style and the palette derived from it (cards, pills, dialogs, menus,
    title bars) stay light in a dark Windows theme. Windows high contrast themes are separate: they keep the
    system colours (a11y.apply_contrast_mode). Qt before 6.8 ignores this call; its Windows style is always light."""
    setter = getattr(app.styleHints(), "setColorScheme", None)
    if setter is not None:
        setter(Qt.ColorScheme.Light)


def install_fonts(app: QApplication) -> None:
    """Use a UI font with good Latin and Chinese coverage, retaining the platform's size and accessibility hints."""
    if a11y.high_contrast():
        return
    font = QFont("Segoe UI")
    font.setFamilies(["Segoe UI", "Microsoft YaHei UI", "Noto Sans CJK SC"])
    font.setPointSize(10)
    app.setFont(font)


def icon(name: str, color: str = INK):
    """Draw the small, consistent navigation icons; no icon font or network asset is required."""
    from PySide6.QtGui import QIcon, QPixmap

    pm = QPixmap(48, 48)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color), 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    def line(x1, y1, x2, y2):
        painter.drawLine(x1, y1, x2, y2)

    def rect(x, y, w, h, radius=3):
        painter.drawRoundedRect(QRectF(x, y, w, h), radius, radius)

    def circle(x, y, r):
        painter.drawEllipse(QRectF(x - r, y - r, 2 * r, 2 * r))

    if name == "dashboard":
        for x, y in ((7, 7), (27, 7), (7, 27), (27, 27)):
            rect(x, y, 14, 14, 3)
    elif name == "database":
        painter.drawEllipse(QRectF(8, 6, 32, 11))
        painter.drawArc(QRectF(8, 22, 32, 11), 180 * 16, 180 * 16)
        painter.drawArc(QRectF(8, 32, 32, 10), 180 * 16, 180 * 16)
        line(8, 11, 8, 37)
        line(40, 11, 40, 37)
    elif name == "client":
        rect(6, 7, 36, 27, 4)
        line(16, 41, 32, 41)
        line(24, 34, 24, 41)
        line(13, 16, 18, 21)
        line(18, 21, 13, 26)
        line(23, 26, 33, 26)
    elif name == "skills":
        circle(24, 24, 8)
        for angle in range(0, 360, 60):
            from math import cos, radians, sin
            r = radians(angle)
            circle(24 + cos(r) * 16, 24 + sin(r) * 16, 4)
    elif name == "settings":
        circle(24, 24, 7)
        circle(24, 24, 16)
        for x1, y1, x2, y2 in ((24, 3, 24, 9), (24, 39, 24, 45), (3, 24, 9, 24), (39, 24, 45, 24),
                               (9, 9, 13, 13), (35, 35, 39, 39), (9, 39, 13, 35), (35, 13, 39, 9)):
            line(x1, y1, x2, y2)
    elif name == "help":
        circle(24, 24, 18)
        path = QPainterPath()
        path.moveTo(17, 18)
        path.cubicTo(17, 9, 32, 9, 32, 18)
        path.cubicTo(32, 25, 24, 25, 24, 31)
        painter.drawPath(path)
        circle(24, 38, 1)
    elif name == "server":
        for y in (7, 26):
            rect(7, y, 34, 15, 3)
            circle(13, y + 7, 1)
            line(29, y + 7, 35, y + 7)
    elif name == "remote":
        circle(24, 24, 17)
        painter.drawEllipse(QRectF(15, 7, 18, 34))
        line(7, 24, 41, 24)
        painter.drawArc(QRectF(9, 12, 30, 24), 25 * 16, 130 * 16)
        painter.drawArc(QRectF(9, 12, 30, 24), 205 * 16, 130 * 16)
    elif name == "shop":
        path = QPainterPath()
        path.moveTo(8, 17)
        path.lineTo(12, 7)
        path.lineTo(36, 7)
        path.lineTo(40, 17)
        path.lineTo(40, 22)
        path.cubicTo(40, 29, 31, 29, 31, 22)
        path.cubicTo(31, 29, 17, 29, 17, 22)
        path.cubicTo(17, 29, 8, 29, 8, 22)
        path.closeSubpath()
        painter.drawPath(path)
        rect(11, 27, 26, 15, 1)
    elif name == "tools":
        line(10, 38, 31, 17)
        painter.drawArc(QRectF(24, 5, 17, 17), 35 * 16, 230 * 16)
        line(31, 17, 38, 10)
        circle(12, 36, 5)
    elif name == "guide":
        path = QPainterPath()
        path.moveTo(24, 12)
        path.cubicTo(18, 6, 10, 7, 7, 9)
        path.lineTo(7, 38)
        path.cubicTo(14, 34, 20, 36, 24, 39)
        path.cubicTo(28, 36, 34, 34, 41, 38)
        path.lineTo(41, 9)
        path.cubicTo(38, 7, 30, 6, 24, 12)
        path.lineTo(24, 39)
        painter.drawPath(path)
    elif name == "logs":
        rect(10, 5, 28, 38, 3)
        for y in (16, 24, 32):
            line(17, y, 31, y)
    elif name == "account":
        circle(24, 15, 8)
        path = QPainterPath()
        path.moveTo(8, 41)
        path.cubicTo(10, 25, 38, 25, 40, 41)
        painter.drawPath(path)
    elif name == "arrow":
        line(10, 24, 38, 24)
        line(28, 14, 38, 24)
        line(28, 34, 38, 24)
    elif name == "check":
        line(10, 25, 20, 35)
        line(20, 35, 39, 13)
    else:
        circle(24, 24, 18)
        line(24, 22, 24, 32)
        circle(24, 15, 1)
    painter.end()
    return QIcon(pm)


def stylesheet() -> str:
    return f"""
    #settingsRoot, #settingsRoot QStackedWidget {{ background: {CANVAS}; }}
    #settingsRoot QScrollArea, #settingsRoot QScrollArea > QWidget > QWidget {{ background: transparent; }}
    #settingsRoot {{ color: {INK}; }}
    #settingsRoot QLabel {{ background: transparent; color: {INK}; }}
    #settingsRoot QLabel[secondary="true"] {{ color: {MUTED}; }}
    #topBar {{ background: {WHITE}; }}
    #sideBar {{ background: {NAVY}; }}
    #mainNavigation {{ background: {NAVY}; border: 0; outline: 0; }}
    #topBar {{ border-bottom: 1px solid {BORDER}; }}
    #sideBar {{ border-right: 1px solid {BORDER}; }}
    #pageTitle {{ font-size: 23px; font-weight: 650; }}
    #pageDescription {{ color: {MUTED}; font-size: 12px; }}
    #brandName {{ font-size: 16px; font-weight: 650; }}
    #brandCaption {{ color: {MUTED}; font-size: 11px; }}
    #navFooter {{ color: #a8bac8; font-size: 10px; }}
    #saveBar {{ background: {WHITE}; border-top: 1px solid {BORDER}; }}
    #settingsRoot QGroupBox {{
        background: {WHITE}; border: 1px solid {BORDER}; border-radius: 8px;
        margin-top: 13px; padding: 18px 16px 13px 16px; font-weight: 600;
    }}
    #settingsRoot QGroupBox::title {{ subcontrol-origin: margin; left: 15px; top: 5px; padding: 0 3px; }}
    #settingsRoot #mcpService QGroupBox {{ padding: 9px 9px 3px 9px; }}
    #mcpService QHeaderView::section {{ padding: 4px 8px; }}
    #mcpService QPushButton[segment="true"]:checked {{
        background: #deedf8; border-color: #accee6; color: {ACCENT_DARK};
    }}
    QPushButton {{
        background: {WHITE}; color: {INK}; border: 1px solid #c6d2dc; border-radius: 6px;
        min-height: 32px; padding: 0 12px; font-weight: 550;
    }}
    QPushButton:hover {{ background: #edf4f9; border-color: {ACCENT}; }}
    QPushButton:pressed {{ background: #dce9f2; }}
    QPushButton:disabled {{ color: #738297; background: #edf1f5; border-color: #d9e1e9; }}
    QPushButton[primary="true"] {{ background: {ACCENT}; color: white; border-color: {ACCENT}; }}
    QPushButton[primary="true"]:hover {{ background: {ACCENT_DARK}; }}
    QPushButton[primary="true"]:disabled {{ background: #8ab8bd; color: white; border-color: #8ab8bd; }}
    QPushButton#wizardLink {{ border: 0; color: {ACCENT_DARK}; padding: 0 4px; text-align: left; }}
    QPushButton[wizardStep="true"] {{
        background: #e7edf2; color: #3c5269; border: 1px solid #c6d2df; text-align: left;
    }}
    QPushButton[wizardStep="true"]:disabled {{ background: #e7edf2; color: #4b5d72; border-color: #c6d2df; }}
    QPushButton[wizardStep="true"][active="true"] {{
        background: #e1eef6; color: {ACCENT_DARK}; border: 2px solid {ACCENT}; font-weight: 650;
    }}
    QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox {{
        background: {WHITE}; color: {INK}; border: 1px solid #c6d2dc; border-radius: 5px;
        min-height: 32px; padding: 0 9px; selection-background-color: {ACCENT};
    }}
    QPlainTextEdit, QTextEdit {{ padding: 7px; }}
    QComboBox::drop-down {{ border: 0; width: 26px; }}
    QComboBox QAbstractItemView {{
        background: white; border: 1px solid {BORDER}; selection-background-color: #dceaf3;
    }}
    QTableWidget, QListWidget, QTreeWidget {{
        background: {WHITE}; alternate-background-color: #f5f8fb; border: 1px solid {BORDER};
        border-radius: 5px; gridline-color: #e7edf3; selection-background-color: #dceaf3; selection-color: {INK};
    }}
    QHeaderView::section {{
        background: #f1f5f9; color: {MUTED}; border: 0; border-bottom: 1px solid {BORDER}; padding: 8px;
    }}
    #homeHero {{ background: {NAVY}; border: 1px solid {NAVY}; border-radius: 10px; }}
    #settingsRoot #homeHero QLabel {{ background: transparent; }}
    #homeHero QLabel {{ color: white; }}
    #homeHero QLabel[secondary="true"], #homeIntro {{ color: #c6d5e1; }}
    #homeEyebrow {{ color: #77c6e8; font-size: 11px; font-weight: 650; }}
    #homeTitle {{ font-size: 24px; font-weight: 650; }}
    #homeHero QPushButton {{ background: transparent; color: white; border-color: #6e879b; }}
    #homeHero QPushButton[primary="true"] {{ background: white; color: {NAVY}; border-color: white; }}
    #homeHero QPushButton[primary="true"]:hover {{ background: #e5f0f7; }}
    #homeSectionTitle {{ font-size: 16px; font-weight: 650; }}
    #stepNumber {{ color: {ACCENT}; background: #e8f1f7; border-radius: 13px; font-size: 12px; font-weight: 700; }}
    #homeCapability {{ color: {MUTED}; background: #edf2f6; border-radius: 5px; padding: 7px 10px; }}
    #authorizationRoot {{ background: {CANVAS}; }}
    #authorizationBrand {{ background: {NAVY}; }}
    #authorizationPane {{ background: {CANVAS}; }}
    #authorizationBrand QLabel {{ color: white; }}
    #authorizationName {{ font-size: 28px; font-weight: 700; }}
    #authorizationCaption {{ color: #a9c3d7; font-size: 13px; }}
    #authorizationHeadline {{ font-size: 28px; font-weight: 650; }}
    #authorizationBody {{ color: #c6d5e1; font-size: 13px; }}
    #authorizationFoot {{ color: #8fa9be; font-size: 11px; }}
    #authorizationExit {{ background: transparent; border: 0; color: {MUTED}; }}
    #authorizationVersion {{ color: {MUTED}; font-size: 11px; }}
    #accountHero {{ background: {WHITE}; border: 1px solid {BORDER}; border-radius: 12px; }}
    #accountEyebrow {{ color: {ACCENT}; font-size: 11px; font-weight: 650; }}
    #accountCard {{ background: white; border: 1px solid {BORDER}; border-radius: 8px; }}
    #accountTitle {{ font-size: 26px; font-weight: 650; }}
    #accountPending {{ background: #eef5fa; border: 1px solid #cddfec; border-radius: 8px; }}
    #accountPanelTitle {{ font-size: 14px; font-weight: 650; color: {ACCENT_DARK}; }}
    #accountCode {{ font-size: 25px; font-weight: 700; color: {NAVY}; letter-spacing: 2px; }}
    QFrame[accountMetric="true"] {{ background: {WHITE}; border: 1px solid {BORDER}; border-radius: 10px; }}
    #accountMetricTitle {{ color: {MUTED}; font-size: 11px; font-weight: 600; }}
    #accountMetricValue {{ color: {INK}; font-size: 18px; font-weight: 650; }}
    #accountMetricDetail {{ font-size: 11px; }}
    #accountIntro {{ color: {MUTED}; }}
    #accountIdentity {{ font-size: 14px; line-height: 1.6; }}
    #accountLocalNote {{ background: #edf3f7; border-radius: 6px; padding: 14px 16px; }}
    #advancedButton {{ text-align: left; color: {MUTED}; border: 0; padding-left: 0; }}
    #shopGate {{ background: white; border: 1px solid {BORDER}; border-radius: 8px; }}
    QFrame[clientsPanel="true"] {{ background: {WHITE}; border: 1px solid {BORDER}; border-radius: 12px; }}
    #sectionTitle {{ font-size: 16px; font-weight: 650; }}
    #clientSummary {{ color: {MUTED}; font-size: 12px; }}
    #clientTable {{
        background: {WHITE}; alternate-background-color: #f7fafc; border: 1px solid {BORDER};
        border-radius: 8px; outline: 0;
    }}
    #clientTable::item {{ padding: 0 10px; border: 0; }}
    #clientTable::item:hover {{ background: #eef5fa; }}
    #clientTable::item:selected {{ background: #d9ecf8; color: {INK}; }}
    #clientTable QHeaderView::section {{
        background: #f3f7fa; color: {MUTED}; border: 0; border-bottom: 1px solid {BORDER};
        padding: 6px 10px; font-weight: 600;
    }}
    #clientDetail {{ background: #f7f9fb; border: 1px solid {BORDER}; border-radius: 9px; }}
    #shopGateTitle {{ font-size: 20px; font-weight: 650; }}
    #shopGateText {{ color: {MUTED}; font-size: 13px; }}
    #shopSearch {{ min-height: 32px; }}
    QPushButton[segment="true"] {{
        background: transparent; color: {MUTED}; border: 1px solid transparent;
        border-radius: 5px; min-height: 28px; padding: 0 10px; font-weight: 550;
    }}
    QPushButton[segment="true"]:hover {{ background: #e7eef4; color: {INK}; border-color: #d1dce5; }}
    QPushButton[segment="true"]:checked {{
        background: {WHITE}; color: {ACCENT_DARK}; border-color: #a9c0d1; font-weight: 650;
    }}
    #choiceTabs {{ background: #e9eff4; border: 1px solid #d7e0e8; border-radius: 6px; padding: 2px; }}
    QFrame[card="true"], QFrame[shopCard="true"] {{
        background: white; border: 1px solid {BORDER}; border-radius: 8px;
    }}
    QFrame[shopCard="true"]:hover {{ border-color: #8bb4cf; }}
    QToolButton {{ border: 1px solid transparent; border-radius: 5px; padding: 5px; }}
    QToolButton:checked {{ background: #dfeaf2; border-color: #c4d5e1; }}
    QCheckBox, QRadioButton {{ spacing: 8px; min-height: 26px; }}
    QScrollArea {{ background: transparent; border: 0; }}
    QScrollBar:vertical {{ background: transparent; width: 11px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: #b3c1d0; border-radius: 4px; min-height: 28px; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar:horizontal {{ background: transparent; height: 11px; margin: 2px; }}
    QScrollBar::handle:horizontal {{ background: #b3c1d0; border-radius: 4px; min-width: 28px; }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
    QProgressBar {{ background: #e2eaf0; border: 0; border-radius: 3px; }}
    QProgressBar::chunk {{ background: {ACCENT}; border-radius: 3px; }}
    QStatusBar {{ background: {WHITE}; color: {MUTED}; border-top: 1px solid {BORDER}; }}
    """


def apply(widget: QWidget) -> None:
    widget.setStyleSheet("" if a11y.high_contrast() else stylesheet())
