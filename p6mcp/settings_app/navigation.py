"""Sectioned, keyboard-accessible navigation for the settings workspace."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QStyle, QStyledItemDelegate, QStyleOptionViewItem

from p6mcp.i18n import tr
from p6mcp.settings_app import a11y
from p6mcp.settings_app.theme import icon

SECTION_ROLE = int(Qt.ItemDataRole.UserRole) + 31
ICON_ROLE = int(Qt.ItemDataRole.UserRole) + 32
PAGE_ROLE = int(Qt.ItemDataRole.UserRole) + 33


class NavigationDelegate(QStyledItemDelegate):
    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        painter.save()
        rect = option.rect
        if index.data(SECTION_ROLE):
            painter.setPen(QColor("#8da5b8"))
            font = QFont(option.font)
            font.setPointSizeF(max(8, font.pointSizeF() - 1))
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(rect.adjusted(20, 10, -10, 0), Qt.AlignmentFlag.AlignVCenter, index.data())
            painter.restore()
            return
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        focused = bool(option.state & QStyle.StateFlag.State_HasFocus)
        if selected or hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#274861" if selected else "#1c394f"))
            painter.drawRoundedRect(rect.adjusted(10, 3, -10, -3), 7, 7)
        if selected:
            painter.setBrush(QColor("#58b9e6"))
            painter.drawRoundedRect(rect.left() + 10, rect.top() + 12, 4, rect.height() - 24, 2, 2)
        icon_value = index.data(ICON_ROLE)
        if icon_value is not None:
            icon_value.paint(painter, rect.left() + 24, rect.top() + (rect.height() - 22) // 2, 22, 22,
                             mode=QIcon.Mode.Active if selected else QIcon.Mode.Normal)
        painter.setPen(QColor("#ffffff" if selected else "#d2dee7"))
        font = QFont(option.font)
        font.setBold(selected)
        painter.setFont(font)
        text_rect = rect.adjusted(58, 0, -14, 0)
        if option.direction == Qt.LayoutDirection.RightToLeft:
            text_rect = rect.adjusted(14, 0, -58, 0)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeading, index.data())
        if focused and not selected:
            painter.setPen(QColor("#8bbbd3"))
            painter.drawLine(rect.left() + 60, rect.bottom() - 5, rect.right() - 16, rect.bottom() - 5)
        painter.restore()

    def sizeHint(self, option, index) -> QSize:
        height = option.fontMetrics.height()
        return QSize(220, height + (8 if index.data(SECTION_ROLE) else 15))


class Navigation(QListWidget):
    """The list keeps page indexes aligned with SettingsWindow.pages; section rows cannot receive focus."""

    def __init__(self):
        super().__init__()
        self.setObjectName("mainNavigation")
        if a11y.high_contrast():
            self.setItemDelegate(a11y.MnemonicDelegate(self))
        else:
            self.setItemDelegate(NavigationDelegate(self))
        self.setSpacing(0)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMouseTracking(True)
        self.setUniformItemSizes(False)

    def add_section(self, key: str) -> None:
        item = QListWidgetItem(tr(key))
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        item.setData(SECTION_ROLE, True)
        item.setSizeHint(self.fontMetrics().size(Qt.TextFlag.TextSingleLine, tr(key)))
        self.addItem(item)

    def add_page(self, key: str, icon_name: str) -> None:
        item = QListWidgetItem(tr(key))
        item.setData(ICON_ROLE, icon(icon_name, "#b6c9d8"))
        item.setData(SECTION_ROLE, False)
        item.setToolTip(tr(key))
        self.addItem(item)

    def fit_to_contents(self) -> None:
        """Keep every destination visible at a stable sidebar height, including on short screens."""
        height = 2 * self.frameWidth()
        for row in range(self.count()):
            section = bool(self.item(row).data(SECTION_ROLE))
            height += self.fontMetrics().height() + (8 if section else 15)
        self.setFixedHeight(height)

    def set_page(self, page: int) -> None:
        """Select a page by its index in PAGES, independently of section header rows."""
        for row in range(self.count()):
            if self.item(row).data(PAGE_ROLE) == page:
                self.setCurrentRow(row)
                return

    def page_at(self, row: int):
        item = self.item(row)
        return item.data(PAGE_ROLE) if item is not None else None

    def page_item(self, page: int):
        return next((self.item(row) for row in range(self.count())
                     if self.item(row).data(PAGE_ROLE) == page), None)
