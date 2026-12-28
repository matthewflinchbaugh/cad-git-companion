"""One modern look on Windows, macOS and Linux, following the system's light or dark mode."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication

ACCENT = "#2f7df6"   # accent blue


def is_dark() -> bool:
    try:
        return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except AttributeError:
        return QGuiApplication.palette().window().color().lightness() < 128


def chip_colors(status: str) -> tuple[QColor, QColor]:
    s = status.lower()
    if "not downloaded" in s:
        return QColor("#e4e7eb" if not is_dark() else "#3a3f46"), QColor("#5b6470" if not is_dark() else "#c3c9d1")
    if "not on server" in s:
        return QColor("#fff1d6"), QColor("#9a5b00")
    if "waiting" in s:
        return QColor("#dbe8ff"), QColor("#1f57c3")
    if "changed" in s or "to push" in s or "behind" in s:
        return QColor("#fff1d6"), QColor("#9a5b00")
    if "sent back" in s or "conflict" in s:
        return QColor("#ffe0e0"), QColor("#b3261e")
    return QColor("#dcf5e3"), QColor("#1e7a3c")


def apply(app: QApplication) -> None:
    app.setStyle("Fusion")
    dark = is_dark()
    c = dict(
        bg="#1b1d21" if dark else "#f5f6f8",
        panel="#202328" if dark else "#ffffff",
        side="#17191c" if dark else "#eef0f3",
        text="#e8eaed" if dark else "#1d2127",
        muted="#9aa3ae" if dark else "#6b7480",
        line="#33373d" if dark else "#e1e4e8",
        field="#2a2e34" if dark else "#ffffff",
        hover="#2b2f35" if dark else "#e6e9ed",
        sel="#3a2a22" if dark else "#fde9df",
        accent=ACCENT,
    )
    pal = QPalette()
    for role, col in ((QPalette.Window, c["bg"]), (QPalette.Base, c["panel"]), (QPalette.AlternateBase, c["bg"]),
                      (QPalette.Text, c["text"]), (QPalette.WindowText, c["text"]), (QPalette.ButtonText, c["text"]),
                      (QPalette.Button, c["field"]), (QPalette.Highlight, c["accent"]),
                      (QPalette.HighlightedText, "#ffffff"), (QPalette.ToolTipBase, c["panel"]),
                      (QPalette.ToolTipText, c["text"]), (QPalette.PlaceholderText, c["muted"])):
        pal.setColor(role, QColor(col))
    app.setPalette(pal)
    app.setStyleSheet(f"""
    QWidget {{ font-size: 13px; }}
    QMainWindow, #center {{ background: {c['bg']}; }}
    #sidebar {{ background: {c['side']}; border-right: 1px solid {c['line']}; }}
    #details {{ background: {c['panel']}; border-left: 1px solid {c['line']}; }}
    #brand {{ font-size: 18px; font-weight: 700; }}
    #brandSub, #muted {{ color: {c['muted']}; }}
    #heading {{ font-size: 22px; font-weight: 700; }}
    #dTitle {{ font-size: 20px; font-weight: 700; }}
    #fieldLabel {{ color: {c['muted']}; font-size: 11px; font-weight: 600; }}
    #empty {{ color: {c['muted']}; font-size: 15px; padding: 60px; }}
    #nav {{ background: transparent; border: none; outline: none; }}
    #nav::item {{ padding: 7px 10px; border-radius: 8px; margin: 1px 0; }}
    #nav::item:hover {{ background: {c['hover']}; }}
    #nav::item:selected {{ background: {c['sel']}; color: {c['accent']}; font-weight: 600; }}
    #grid {{ background: transparent; border: none; outline: none; }}
    QLineEdit, QComboBox {{ background: {c['field']}; border: 1px solid {c['line']}; border-radius: 8px;
                           padding: 6px 10px; min-height: 18px; }}
    QLineEdit:focus, QComboBox:focus {{ border: 1px solid {c['accent']}; }}
    QComboBox::drop-down {{ border: none; width: 22px; }}
    QPushButton {{ border-radius: 8px; padding: 7px 14px; border: 1px solid {c['line']}; background: {c['field']}; }}
    QPushButton:hover {{ background: {c['hover']}; }}
    QPushButton:disabled {{ color: {c['muted']}; }}
    QPushButton#primary {{ background: {c['accent']}; color: white; border: none; font-weight: 600; }}
    QPushButton#primary:hover {{ background: #4a90ff; }}
    QPushButton#primary:disabled {{ background: {c['line']}; color: {c['muted']}; }}
    QPushButton#ghost {{ background: transparent; }}
    QPushButton#ghost:hover {{ background: {c['hover']}; }}
    QPushButton#flat {{ background: transparent; border: none; text-align: left; padding: 6px 10px; }}
    QPushButton#flat:hover {{ background: {c['hover']}; }}
    QToolButton#more {{ border: 1px solid {c['line']}; border-radius: 8px; padding: 6px 10px; background: transparent; }}
    QToolButton#more::menu-indicator {{ image: none; }}
    QToolButton#more:hover {{ background: {c['hover']}; }}
    QTabWidget::pane {{ border: 1px solid {c['line']}; border-radius: 8px; top: -1px; }}
    QTabBar::tab {{ padding: 6px 14px; border: none; color: {c['muted']}; }}
    QTabBar::tab:selected {{ color: {c['text']}; border-bottom: 2px solid {c['accent']}; font-weight: 600; }}
    QTableWidget {{ border: none; gridline-color: transparent; selection-background-color: {c['sel']};
                    selection-color: {c['text']}; }}
    QHeaderView::section {{ background: transparent; border: none; border-bottom: 1px solid {c['line']};
                            padding: 6px; color: {c['muted']}; font-weight: 600; }}
    QSplitter::handle {{ background: transparent; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: {c['line']}; border-radius: 4px; min-height: 30px; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
    QMenu {{ background: {c['panel']}; border: 1px solid {c['line']}; border-radius: 8px; padding: 4px; }}
    QMenu::item {{ padding: 6px 18px; border-radius: 6px; }}
    QMenu::item:selected {{ background: {c['sel']}; color: {c['text']}; }}
    QMenu::item:disabled {{ color: {c['muted']}; }}
    QMenu::separator {{ height: 1px; background: {c['line']}; margin: 4px 8px; }}
    QStatusBar {{ background: {c['side']}; color: {c['muted']}; border-top: 1px solid {c['line']}; }}
    QCheckBox {{ color: {c['muted']}; }}
    """)
