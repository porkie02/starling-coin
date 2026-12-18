"""Desktop wallet built with Qt."""
import argparse
import html
import json
import os
import shutil
import sys
import threading
import time

from PySide6.QtCore import QObject, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QDialog, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QPlainTextEdit, QProgressDialog, QPushButton, QSizePolicy, QSlider, QStackedWidget, QSystemTrayIcon, QTableWidget,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

import explorer
import mascot
import segno
import mining
import starlingcoin
import stratum

TITLE = starlingcoin.NAME
NOTICE = "Experimental software with no independent security audit. Don't rely on these coins having any value."

# Night blue with the yellow from Starling's icon, and coral for coins that aren't ready.
THEMES = {
    "dark": {"back": "#16223d", "side": "#0f182c", "raise": "#233459", "line": "#3d517d",
             "text": "#f3f6fc", "soft": "#b0bdd8", "main": "#ffd24a", "on": "#1a2340",
             "hover": "#ffe183", "gold": "#ff9b70", "warn": "#ffd24a", "bad": "#ffa3a3", "good": "#8be3a9"},
    "light": {"back": "#f7f9fd", "side": "#e4eaf6", "raise": "#ffffff", "line": "#bcc8df",
              "text": "#14213d", "soft": "#52617f", "main": "#1f3f8f", "on": "#ffffff",
              "hover": "#2c54b4", "gold": "#d9602b", "warn": "#7d5200", "bad": "#b3261e", "good": "#1b7a43"},
}
theme = dict(THEMES["dark"])            # shared by the style sheet and the hand-drawn parts

STYLE = """
* {{ font-size: 14px; color: {text}; }}
QMainWindow, QDialog, QMessageBox, QInputDialog, QProgressDialog, QStackedWidget, #page {{ background: {back}; }}
#side {{ background: {side}; }}
#brand {{ font-size: 17px; font-weight: 600; }}
#notice {{ color: {warn}; font-size: 13px; }}
QLabel {{ background: transparent; }}
QLabel[look="title"] {{ font-size: 24px; font-weight: 600; }}
QLabel[look="head"] {{ font-size: 16px; font-weight: 600; }}
QLabel[look="huge"] {{ font-size: 52px; font-weight: 300; }}
QLabel[look="unit"] {{ font-size: 20px; color: {soft}; padding-bottom: 8px; }}
QLabel[look="figure"] {{ font-size: 20px; }}
QLabel[look="soft"] {{ color: {soft}; font-size: 13px; }}
QLabel[tone="bad"] {{ color: {bad}; }}
QLabel[tone="good"] {{ color: {good}; }}
QPushButton {{ background: transparent; border: 1px solid {line}; border-radius: 6px; padding: 9px 18px; }}
QPushButton:hover {{ border-color: {main}; }}
QPushButton:focus {{ border: 2px solid {main}; padding: 8px 17px; }}
QPushButton:disabled {{ color: {soft}; }}
QPushButton[look="main"] {{ background: {main}; color: {on}; border-color: {main}; font-weight: 600; }}
QPushButton[look="main"]:hover {{ background: {hover}; }}
QPushButton[look="main"]:focus {{ border: 2px solid {text}; }}
QPushButton[look="main"]:disabled {{ background: {line}; color: {soft}; border-color: {line}; }}
QPushButton[look="nav"] {{ border: 2px solid transparent; border-radius: 6px; padding: 9px 12px; text-align: left; color: {soft}; }}
QPushButton[look="nav"]:hover {{ color: {text}; }}
QPushButton[look="nav"]:checked {{ background: {raise}; color: {text}; font-weight: 600; }}
QPushButton[look="nav"]:focus {{ border: 2px solid {main}; }}
QLineEdit, QPlainTextEdit {{ background: {raise}; border: 1px solid {line}; border-radius: 6px; padding: 9px 11px;
    selection-background-color: {main}; selection-color: {on}; }}
QLineEdit:focus, QPlainTextEdit:focus {{ border: 2px solid {main}; padding: 8px 10px; }}
#word {{ background: {raise}; border-radius: 6px; padding: 10px 12px; font-size: 16px; }}
QTableWidget {{ background: transparent; border: none; outline: none; selection-background-color: {raise}; selection-color: {text}; }}
QTableWidget::item {{ border-bottom: 1px solid {line}; padding: 0 10px 0 0; }}
QTableWidget:focus {{ border-left: 2px solid {main}; }}
QHeaderView, QHeaderView::section {{ background: transparent; border: none; color: {soft}; font-size: 13px; padding: 0 10px 0 1px; }}
QTableCornerButton::section {{ background: transparent; border: none; }}
QTabWidget::pane {{ border: none; border-top: 1px solid {line}; padding-top: 14px; }}
QTabBar {{ background: transparent; }}
QTabBar::tab {{ background: transparent; color: {soft}; padding: 10px 4px; margin-right: 24px; border-bottom: 3px solid transparent; }}
QTabBar::tab:selected {{ color: {text}; border-bottom: 3px solid {main}; }}
QTabBar::tab:focus {{ color: {main}; }}
QSlider {{ min-height: 26px; }}
QSlider::groove:horizontal {{ height: 6px; background: {line}; border-radius: 3px; }}
QSlider::sub-page:horizontal {{ background: {main}; border-radius: 3px; }}
QSlider::handle:horizontal {{ width: 18px; margin: -7px 0; border-radius: 9px; background: {main}; border: 1px solid {back}; }}
QSlider::handle:horizontal:focus {{ border: 3px solid {text}; width: 14px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {line}; border-radius: 5px; min-height: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; height: 0; }}
QToolTip {{ background: {raise}; color: {text}; border: 1px solid {line}; padding: 4px; }}
QProgressBar {{ background: {line}; border: none; border-radius: 3px; max-height: 6px; }}
QProgressBar::chunk {{ background: {main}; border-radius: 3px; }}
"""


def use_theme(name):
    theme.update(THEMES[name])
    app = QApplication.instance()
    scheme = Qt.ColorScheme.Dark if name == "dark" else Qt.ColorScheme.Light
    app.styleHints().setColorScheme(scheme)     # also colours the window's title bar
    app.setStyleSheet(STYLE.format(**theme))


def app_icon():
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        icon.addPixmap(QPixmap.fromImage(mascot.picture(size)))
    return icon


def bird(size, tile=True):
    """Starling as a label, drawn at double size so he stays sharp on high-resolution screens."""
    w, picture = QLabel(), QPixmap.fromImage(mascot.picture(size * 2, tile))
    picture.setDevicePixelRatio(2)
    w.setPixmap(picture)
    w.setFixedSize(size, size)
    w.setAccessibleName("Starling the bird")
    return w


def load_settings(folder):
    try:
        with open(os.path.join(folder, "settings.json"), encoding="utf-8") as f:
            settings = json.load(f)
        return settings if isinstance(settings, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(folder, settings):
    try:
        starlingcoin.write_private(os.path.join(folder, "settings.json"), json.dumps(settings).encode())
    except OSError:
        pass                            # only a preference, so not worth interrupting for


class Tasks(QObject):
    """Runs slow work off the screen thread and hands the result back to it."""
    finished = Signal(object, object)

    def __init__(self):
        super().__init__()
        self.finished.connect(lambda callback, value: callback(value), Qt.QueuedConnection)

    def run(self, work, done, failed):
        def go():
            try:
                value, callback = work(), done
            except starlingcoin.Invalid as e:
                value, callback = str(e), failed
            except Exception as e:
                value, callback = f"Something went wrong: {e}", failed
            self.finished.emit(callback, value)
        threading.Thread(target=go, daemon=True).start()


def label(text="", look=None, select=False):
    w = QLabel(text)
    w.setTextFormat(Qt.PlainText)
    w.setWordWrap(True)
    if look:
        w.setProperty("look", look)
    if select:
        w.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
    return w


def say(w, text, tone=""):
    w.setText(text)
    if w.property("tone") != tone:
        w.setProperty("tone", tone)
        w.style().unpolish(w)
        w.style().polish(w)


def button(text, action, look=None):
    w = QPushButton(text)
    w.setCursor(Qt.PointingHandCursor)
    if look:
        w.setProperty("look", look)
    w.clicked.connect(lambda: action())
    return w


def password_box():
    w = QLineEdit()
    w.setEchoMode(QLineEdit.Password)
    return w


def field(box, text, w):
    """A label above its input, linked for screen readers."""
    title = label(text)
    title.setBuddy(w)
    w.setAccessibleName(text)
    box.addWidget(title)
    box.addWidget(w)
    box.addSpacing(10)


def in_row(*widgets):
    row = QHBoxLayout()
    row.setSpacing(10)
    for w in widgets:
        row.addWidget(w)
    row.addStretch()
    return row


def table(columns, stretch):
    w = QTableWidget(0, len(columns))
    w.setHorizontalHeaderLabels(columns)
    w.setEditTriggers(QAbstractItemView.NoEditTriggers)
    w.setSelectionBehavior(QAbstractItemView.SelectRows)
    w.setShowGrid(False)
    w.setTextElideMode(Qt.ElideMiddle)
    w.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
    w.verticalHeader().hide()
    w.verticalHeader().setDefaultSectionSize(42)
    head = w.horizontalHeader()
    head.setHighlightSections(False)
    head.setFixedHeight(34)
    head.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    head.setSectionResizeMode(QHeaderView.ResizeToContents)
    head.setSectionResizeMode(stretch, QHeaderView.Stretch)
    return w


def fill(w, rows):
    if w.property("rows") == repr(rows):
        return
    w.setProperty("rows", repr(rows))
    w.setRowCount(len(rows))
    for y, row in enumerate(rows):
        for x, text in enumerate(row):
            item = QTableWidgetItem(str(text))
            item.setToolTip(str(text))
            w.setItem(y, x, item)


def nav_icon(name):
    """Simple line icons on a 24 by 24 grid, in normal and selected colours."""
    icon = QIcon()
    for state, shade in ((QIcon.Off, theme["soft"]), (QIcon.On, theme["main"])):
        picture = QPixmap(48, 48)
        picture.fill(Qt.transparent)
        p = QPainter(picture)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(2, 2)
        p.setPen(QPen(QColor(shade), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))

        def lines(*points):
            path = QPainterPath(QPointF(*points[0]))
            for point in points[1:]:
                path.lineTo(*point)
            p.drawPath(path)
        if name == "Overview":
            p.drawEllipse(QRectF(3.5, 3.5, 17, 17))
            p.drawEllipse(QRectF(8, 8, 8, 8))
        elif name == "Send":
            lines((6, 18), (18, 6))
            lines((9, 6), (18, 6), (18, 15))
        elif name == "Receive":
            lines((18, 6), (6, 18))
            lines((15, 18), (6, 18), (6, 9))
        elif name == "Transactions":
            for y in (6, 12, 18):
                lines((4, y), (5, y))
                lines((9, y), (20, y))
        elif name == "Mining":
            p.drawRoundedRect(QRectF(6.5, 6.5, 11, 11), 2, 2)
            for at in (9.5, 14.5):
                lines((at, 3), (at, 6))
                lines((at, 18), (at, 21))
                lines((3, at), (6, at))
                lines((18, at), (21, at))
        elif name == "Machines":
            p.drawRoundedRect(QRectF(3.5, 5.5, 17, 13), 2, 2)
            p.drawEllipse(QRectF(6, 8, 8, 8))
            for y in (9.5, 14.5):
                lines((17, y), (17.5, y))
        elif name == "Explorer":
            p.drawEllipse(QRectF(4, 4, 12, 12))
            lines((14.5, 14.5), (20, 20))
        elif name == "Network":
            lines((7.5, 8), (10.5, 15.5))
            lines((16.5, 8), (13.5, 15.5))
            lines((8.5, 6), (15.5, 6))
            for x, y in ((6, 6), (18, 6), (12, 18)):
                p.drawEllipse(QPointF(x, y), 2.5, 2.5)
        else:
            for y, knob in ((7, 15), (17, 9)):
                lines((4, y), (20, y))
                p.setBrush(QColor(theme["side"]))
                p.drawEllipse(QPointF(knob, y), 2.7, 2.7)
        p.end()
        icon.addPixmap(picture, QIcon.Normal, state)
    return icon


class MaturityTrack(QWidget):
    """One step for each confirmation. Gold steps are your mined coins, moving to the right."""

    def __init__(self):
        super().__init__()
        self.checks = set()
        self.setFixedHeight(34)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def show_checks(self, checks):
        if set(checks) != self.checks:
            self.checks = set(checks)
            self.setToolTip(f"{len(checks)} of your mined blocks are still maturing")
            self.setAccessibleName(self.toolTip())
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        steps = starlingcoin.MATURITY - 1
        pitch = self.width() / steps
        for i in range(steps):
            mine = i + 1 in self.checks
            p.setBrush(QColor(theme["gold"] if mine else theme["line"]))
            height = self.height() if mine else 10
            p.drawRoundedRect(QRectF(i * pitch, (self.height() - height) / 2, max(1.5, pitch - 2.5), height),
                              1.5, 1.5)


class RateChart(QWidget):
    """Your mining speed over the last two minutes."""

    def __init__(self):
        super().__init__()
        self.samples = []
        self.setMinimumHeight(110)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAccessibleName("Mining speed over the last two minutes")

    def add(self, rate):
        self.samples = (self.samples + [rate])[-120:]
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height() - 2
        p.setPen(QPen(QColor(theme["line"]), 1))
        p.drawLine(QPointF(0, h), QPointF(w, h))
        top = max(self.samples, default=0) * 1.15
        if not top or len(self.samples) < 2:
            return
        step = w / 119
        start = w - step * (len(self.samples) - 1)
        line = QPainterPath()
        for i, rate in enumerate(self.samples):
            point = QPointF(start + i * step, h - rate / top * (h - 4))
            line.lineTo(point) if i else line.moveTo(point)
        area = QPainterPath(line)
        area.lineTo(w, h)
        area.lineTo(start, h)
        shade = QColor(theme["main"])
        shade.setAlpha(45)
        p.fillPath(area, shade)
        p.setPen(QPen(QColor(theme["main"]), 2))
        p.drawPath(line)


class SetupDialog(QDialog):
    """First run: create a wallet and check the phrase was written down, or restore one."""

    def __init__(self, wallet, tasks, parent=None):
        super().__init__(parent)
        self.wallet, self.tasks, self.check = wallet, tasks, []
        self.setWindowTitle(f"Set up your wallet - {TITLE}")
        self.setMinimumSize(620, 560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 28, 32, 20)
        layout.setSpacing(8)
        self.title = label("Set up your wallet", "title")
        top = QHBoxLayout()
        top.setSpacing(14)
        top.addWidget(bird(64))
        top.addWidget(self.title, 1)
        layout.addLayout(top)
        notice = label(f"{NOTICE} {starlingcoin.DISCLAIMER}")
        notice.setObjectName("notice")
        layout.addWidget(notice)
        layout.addSpacing(6)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)
        self.message = label()
        self.message.setMinimumHeight(40)
        layout.addWidget(self.message)

        # page 0: create or restore
        tabs = QTabWidget()
        tabs.tabBar().setDrawBase(False)
        page, box = self.blank()
        self.new1, self.new2 = password_box(), password_box()
        field(box, "Password (10 characters or more)", self.new1)
        field(box, "Type it again", self.new2)
        self.create_button = button("Create wallet", self.create, "main")
        box.addLayout(in_row(self.create_button))
        box.addStretch()
        tabs.addTab(page, "Create a new wallet")
        page, box = self.blank()
        self.phrase = QPlainTextEdit()
        self.phrase.setTabChangesFocus(True)
        self.phrase.setFixedHeight(76)
        self.old1 = password_box()
        field(box, "12-word recovery phrase", self.phrase)
        field(box, "New password (10 characters or more)", self.old1)
        self.restore_button = button("Restore wallet", self.restore, "main")
        box.addLayout(in_row(self.restore_button))
        box.addStretch()
        tabs.addTab(page, "Restore a wallet")
        self.pages.addWidget(tabs)

        # page 1: show the phrase
        page, box = self.blank()
        box.addWidget(label("These 12 words are the only way to get your wallet back if you lose this "
                            "computer or forget your password. Write them on paper, in order. Anyone who "
                            "has them can take your coins, so never send them to anyone."))
        box.addSpacing(8)
        grid = QGridLayout()
        grid.setSpacing(8)
        self.words = [label() for _ in range(12)]
        for i, w in enumerate(self.words):
            w.setObjectName("word")
            grid.addWidget(w, i % 4, i // 4)
        box.addLayout(grid)
        box.addSpacing(12)
        self.written = button("I've written them down", self.ask, "main")
        box.addLayout(in_row(self.written))
        box.addStretch()
        self.pages.addWidget(page)

        # page 2: check it
        page, box = self.blank()
        self.answer_labels = [label() for _ in range(3)]
        self.answers = [QLineEdit() for _ in range(3)]
        for title, w in zip(self.answer_labels, self.answers):
            title.setBuddy(w)
            box.addWidget(title)
            box.addWidget(w)
            box.addSpacing(8)
        self.finish_button = button("Finish", self.finish, "main")
        box.addLayout(in_row(self.finish_button, button("Show the words again", lambda: self.show_page(1))))
        box.addStretch()
        self.pages.addWidget(page)

    @staticmethod
    def blank():
        page, box = QWidget(), QVBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)
        page.setLayout(box)
        return page, box

    def show_page(self, number):
        self.message.clear()
        self.title.setText(("Set up your wallet", "Write down your recovery phrase",
                            "Type these words from your copy")[number])
        self.pages.setCurrentIndex(number)

    def work(self, pressed, job, done):
        pressed.setEnabled(False)
        say(self.message, "Working...")

        def finished(value):
            pressed.setEnabled(True)
            self.message.clear()
            done(value)

        def failed(text):
            pressed.setEnabled(True)
            say(self.message, text, "bad")
        self.tasks.run(job, finished, failed)

    def create(self):
        if self.new1.text() != self.new2.text():
            return say(self.message, "The passwords don't match.", "bad")
        password = self.new1.text()
        self.work(self.create_button, lambda: self.wallet.begin(password), self.created)

    def created(self, result):
        self.new1.clear()
        self.new2.clear()
        for i, (w, word) in enumerate(zip(self.words, result["phrase"].split()), 1):
            w.setText(f"{i}.  {word}")
        self.check = result["check"]
        for title, w, number in zip(self.answer_labels, self.answers, self.check):
            title.setText(f"Word {number}")
            w.setAccessibleName(f"Word {number}")
        self.show_page(1)

    def ask(self):
        self.show_page(2)
        self.answers[0].setFocus()

    def finish(self):
        answers = [w.text() for w in self.answers]
        self.work(self.finish_button, lambda: self.wallet.confirm(answers), lambda _: self.accept())

    def restore(self):
        phrase, password = self.phrase.toPlainText(), self.old1.text()
        self.work(self.restore_button, lambda: self.wallet.restore(phrase, password),
                  lambda _: self.accept())


def keep_awake(on):
    """Stop Windows sleeping while machines mine through this wallet. The screen can still turn off."""
    if sys.platform == "win32":
        import ctypes
        continuous, system = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(continuous | (system if on else 0))


class QrCode(QWidget):
    """The address as a QR code, so a phone can read it."""

    def __init__(self):
        super().__init__()
        self.cells = []
        self.setFixedSize(196, 196)
        self.setAccessibleName("QR code of your address")

    def show_text(self, text):
        self.cells = [list(row) for row in segno.make(text, error="m", boost_error=False).matrix] if text else []
        self.update()

    def paintEvent(self, _):
        if not self.cells:
            return
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("white"))        # dark on light, or phones can't read it
        size = len(self.cells) + 8                      # four blank cells round the edge
        cell = self.width() / size
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("black"))
        for y, row in enumerate(self.cells):
            for x, on in enumerate(row):
                if on:
                    p.drawRect(QRectF((x + 4) * cell, (y + 4) * cell, cell + 0.5, cell + 0.5))
        p.end()


def in_words(seconds):
    if seconds < 1.5:
        return "second"
    if seconds < 90:
        return f"{round(seconds)} seconds"
    if seconds < 5400:
        return f"{round(seconds / 60)} minutes"
    return f"{seconds / 3600:.1f} hours"


class MainWindow(QMainWindow):
    updated = Signal(object)

    def __init__(self, chain, wallet, miner, network, folder, tasks):
        super().__init__()
        self.stratum = stratum.Stratum(chain, lambda: wallet.address, miner.blocked)
        self.chain, self.wallet, self.miner, self.network = chain, wallet, miner, network
        self.folder, self.tasks = folder, tasks
        self.view = starlingcoin.View(chain, wallet, miner, network, rows=500)
        self.setWindowTitle(TITLE)
        self.setMinimumSize(880, 620)
        self.resize(1040, 700)

        side, menu = QFrame(), QVBoxLayout()
        side.setObjectName("side")
        side.setFixedWidth(220)
        menu.setContentsMargins(14, 20, 14, 18)
        menu.setSpacing(4)
        name = label(starlingcoin.NAME)
        name.setObjectName("brand")
        brand = QHBoxLayout()
        brand.setContentsMargins(8, 0, 0, 0)
        brand.setSpacing(10)
        brand.addWidget(bird(40))
        brand.addWidget(name, 1)
        menu.addLayout(brand)
        menu.addSpacing(18)

        self.pages, self.nav = QStackedWidget(), QButtonGroup(self)
        for number, (name, build) in enumerate((
                ("Overview", self.build_overview), ("Send", self.build_send),
                ("Receive", self.build_receive), ("Transactions", self.build_activity),
                ("Mining", self.build_mining),
                *([("Machines", self.build_machines)] if starlingcoin.ASIC_MINING else []),
                ("Explorer", self.build_explorer),
                ("Network", self.build_network), ("Settings", self.build_settings))):
            page, box = QWidget(), QVBoxLayout()
            page.setObjectName("page")
            box.setContentsMargins(36, 20, 36, 24)
            box.setSpacing(8)
            notice = label(NOTICE)
            notice.setObjectName("notice")
            box.addWidget(notice)
            box.addSpacing(8)
            if name != "Overview":
                box.addWidget(label(name, "title"))
                box.addSpacing(8)
            build(box)
            page.setLayout(box)
            self.pages.addWidget(page)
            item = button(name, lambda: None, "nav")
            item.setCheckable(True)
            item.setFocusPolicy(Qt.TabFocus)
            item.setIconSize(QSize(20, 20))
            self.nav.addButton(item, number)
            menu.addWidget(item)
        self.nav.button(0).setChecked(True)
        self.nav.idClicked.connect(self.pages.setCurrentIndex)
        menu.addStretch()
        self.side_mining, self.side_peers, self.side_block = (label(look="soft") for _ in range(3))
        for w in (self.side_mining, self.side_peers, self.side_block):
            w.setContentsMargins(8, 0, 0, 0)
            menu.addWidget(w)
        side.setLayout(menu)

        centre, across = QWidget(), QHBoxLayout()
        across.setContentsMargins(0, 0, 0, 0)
        across.setSpacing(0)
        across.addWidget(side)
        across.addWidget(self.pages, 1)
        centre.setLayout(across)
        self.setCentralWidget(centre)
        centre.setFocusPolicy(Qt.ClickFocus)
        centre.setFocus()               # no outline until someone uses the keyboard
        self.draw_icons()

        self.tray, self.found_seen = None, None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(app_icon(), self)
            self.tray.setToolTip(TITLE)
            self.tray.activated.connect(lambda *_: (self.showNormal(), self.raise_(), self.activateWindow()))
            self.tray.show()
        if starlingcoin.ASIC_MINING and load_settings(self.folder).get("machines"):
            QTimer.singleShot(0, self.toggle_machines)
        self.updated.connect(self.show_status, Qt.QueuedConnection)
        self.stopping = threading.Event()
        threading.Thread(target=self.watch, daemon=True).start()

    def draw_icons(self):
        for item in self.nav.buttons():
            item.setIcon(nav_icon(item.text()))

    # -- screens
    def build_overview(self, box):
        self.update_note = QLabel()
        self.update_note.setObjectName("notice")
        self.update_note.setTextFormat(Qt.RichText)
        self.update_note.setOpenExternalLinks(True)
        self.update_note.setWordWrap(True)
        self.update_note.hide()
        box.addWidget(self.update_note)
        box.addWidget(label("Ready to spend"))
        self.balance = label("0.00", "huge", select=True)
        self.balance.setWordWrap(False)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self.balance, 0, Qt.AlignBottom)
        row.addWidget(label(starlingcoin.TICKER, "unit"), 0, Qt.AlignBottom)
        row.addStretch()
        box.addLayout(row)
        box.addSpacing(10)
        self.maturing = label(look="head")
        box.addWidget(self.maturing)
        self.track = MaturityTrack()
        box.addWidget(self.track)
        ends = QHBoxLayout()
        ends.addWidget(label("Just mined", "soft"))
        end = label("Ready", "soft")
        end.setAlignment(Qt.AlignRight)
        ends.addWidget(end)
        box.addLayout(ends)
        self.next_ready = label()
        box.addWidget(self.next_ready)
        box.addSpacing(16)
        box.addWidget(label("Latest transactions", "head"))
        self.recent = table(["Type", "Amount", "State", "Date"], 2)
        self.recent.horizontalHeader().hide()
        self.no_recent, empty = QWidget(), QHBoxLayout()
        empty.setContentsMargins(0, 0, 0, 0)
        empty.setSpacing(16)
        empty.addWidget(bird(120, tile=False))
        empty.addWidget(label("Nothing in the nest yet. Start mining or share your address to get your first coins."), 1)
        self.no_recent.setLayout(empty)
        box.addWidget(self.no_recent)
        box.addWidget(self.recent, 1)
        self.filler = QWidget()
        box.addWidget(self.filler, 1)

    def build_send(self, box):
        form, inner = QWidget(), QVBoxLayout()
        form.setMaximumWidth(600)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(6)
        self.to, self.amount, self.fee, self.password = QLineEdit(), QLineEdit(), QLineEdit("0.01"), password_box()
        self.to.setPlaceholderText("ST...")
        field(inner, "Pay to", self.to)
        pair = QHBoxLayout()
        pair.setSpacing(14)
        for text, w in ((f"Amount ({starlingcoin.TICKER})", self.amount), (f"Miner fee ({starlingcoin.TICKER})", self.fee)):
            column = QVBoxLayout()
            column.setSpacing(6)
            field(column, text, w)
            pair.addLayout(column)
        inner.addLayout(pair)
        self.available = label(look="soft")
        inner.addWidget(self.available)
        inner.addSpacing(10)
        field(inner, "Wallet password", self.password)
        self.password.returnPressed.connect(self.send)
        self.send_button = button("Send", self.send, "main")
        inner.addLayout(in_row(self.send_button))
        self.send_message = label(select=True)
        inner.addSpacing(6)
        inner.addWidget(self.send_message)
        form.setLayout(inner)
        box.addWidget(form)
        box.addStretch()

    def build_receive(self, box):
        box.addWidget(label("Share this address to receive coins. It's safe to give to anyone."))
        box.addSpacing(6)
        self.address = QLineEdit()
        self.address.setReadOnly(True)
        self.address.setMaximumWidth(600)
        self.address.setAccessibleName("Your address")
        self.address.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        box.addWidget(self.address)
        box.addSpacing(6)
        self.copy_button = button("Copy address", self.copy_address, "main")
        box.addLayout(in_row(self.copy_button))
        box.addSpacing(16)
        self.qr = QrCode()
        box.addWidget(self.qr)
        box.addStretch()

    def build_activity(self, box):
        self.all_activity = table(["Type", "Amount", "State", "Address", "Date"], 3)
        box.addWidget(self.all_activity, 1)

    def build_mining(self, box):
        self.rate = label("0", "huge")
        self.rate.setAccessibleName("Your mining speed")
        self.rate.setWordWrap(False)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self.rate, 0, Qt.AlignBottom)
        self.rate_unit = label("H/s", "unit")
        row.addWidget(self.rate_unit, 0, Qt.AlignBottom)
        row.addStretch()
        box.addLayout(row)
        self.chart = RateChart()
        box.addWidget(self.chart, 1)
        box.addWidget(label("Last two minutes", "soft"))
        box.addSpacing(12)

        most = mining.available_cores()
        self.cores = QSlider(Qt.Horizontal)
        self.cores.setRange(1, max(most, 2))
        self.cores.setEnabled(most > 1)
        self.cores.setValue(self.miner.cores)
        self.cores.setPageStep(1)
        self.cores.setMaximumWidth(360)
        self.cores.setAccessibleName("Processor cores to use")
        self.cores_text = label()
        self.cores.valueChanged.connect(self.change_cores)
        self.mine_button = button("Start mining", self.toggle_mining, "main")
        self.mine_button.setMinimumWidth(140)
        box.addWidget(self.cores_text)
        row = QHBoxLayout()
        row.setSpacing(24)
        row.addWidget(self.cores, 1)
        row.addWidget(self.mine_button)
        row.addStretch()
        box.addLayout(row)
        self.mine_message = label()
        box.addWidget(self.mine_message)
        box.addSpacing(10)

        figures = QGridLayout()
        figures.setVerticalSpacing(2)
        self.found, self.reward, self.difficulty = (label(look="figure") for _ in range(3))
        for x, (text, w) in enumerate((("Blocks found this session", self.found),
                                       ("Reward for the next block", self.reward),
                                       ("Average hashes per block", self.difficulty))):
            figures.addWidget(w, 0, x)
            figures.addWidget(label(text, "soft"), 1, x)
        box.addLayout(figures)
        box.addSpacing(10)
        box.addWidget(label("More cores use more electricity and make more heat and noise. The difficulty follows the "
                            "whole network, so blocks settle at about one every 30 seconds.", "soft"))
        self.show_cores(self.miner.cores)

    def build_machines(self, box):
        box.addWidget(label("Let SHA-256 mining machines on your home network, such as a Bitaxe or an Antminer, "
                            "mine into this wallet."))
        box.addSpacing(6)
        self.machines_button = button("Let machines connect", self.toggle_machines, "main")
        box.addLayout(in_row(self.machines_button))
        self.machines_message = label()
        box.addWidget(self.machines_message)
        self.machines_odds = label()
        box.addWidget(self.machines_odds)
        self.machines_warning = label()
        box.addWidget(self.machines_warning)
        box.addSpacing(6)
        self.machines_how = label("", select=True)
        box.addWidget(self.machines_how)
        box.addSpacing(10)
        self.machines = table(["Machine", "Paid to", "Speed", "Shares", "Late", "Refused", "Last share"], 1)
        self.machines.setColumnWidth(0, 130)
        box.addWidget(self.machines, 1)
        box.addWidget(label("One machine is far faster than any computer. The difficulty will rise to match it, so "
                            "ordinary computers will rarely find a block afterwards. To experiment, use a separate "
                            "data folder. Late shares arrived just after a new block. They're normal, especially "
                            "while blocks are coming quickly.", "soft"))
        self.machines_error, self.network_speed, self.awake, self.found_seen = "", None, False, None

    def toggle_machines(self):
        on = not self.stratum.listener
        self.remember(machines=on)      # so a restart doesn't quietly stop the machines
        self.machines_error = ""
        if on:
            try:
                self.stratum.start()
            except OSError:
                self.machines_error = f"Port {self.stratum.port} is already in use. Is another copy running?"
        else:
            self.stratum.stop()
        self.show_machines()

    def show_machines(self):
        s = self.stratum.status()
        self.machines_button.setText("Stop machines connecting" if s["on"] else "Let machines connect")
        busy = s["on"] and any(m["last"] and time.time() - m["last"] < 300 for m in s["machines"])
        if busy != self.awake:
            self.awake = busy
            keep_awake(busy)
        if not s["on"]:
            say(self.machines_message, self.machines_error, "bad")
            self.machines_how.setText("")
            self.machines_warning.setText("")
            self.machines_odds.setText("")
            return fill(self.machines, [])
        self.machines_odds.setText(self.odds(sum(m["rate"] for m in s["machines"])))
        blocked, count = self.miner.blocked(), len(s["machines"])
        if blocked:
            say(self.machines_message, blocked + " Machines will wait until then.", "bad")
        else:
            say(self.machines_message, f"{count} connected, {s['found']:,} blocks found this session."
                if count else "Ready. Waiting for a machine to connect.", "good")
        self.machines_how.setText(f"Address:  stratum+tcp://{stratum.local_address()}:{s['port']}\n"
                                  "User name:  any name, such as garage. Coins go to this wallet.\nPassword:  x\n"
                                  "To pay a different wallet, use its Starling Coin address as the user name.")
        away = [m["name"] for m in s["machines"] if m["address"] != self.wallet.address]
        say(self.machines_warning, f"{', '.join(away)} is mining for a different wallet, so its coins won't appear here. "
            "To change that, set its user name to a simple name such as garage." if away else "", "bad")
        fill(self.machines, [[m["name"], "This wallet" if m["address"] == self.wallet.address else m["address"], starlingcoin.format_speed(m["rate"]) if m["rate"] else "Measuring",
                              f"{m['shares']:,}", f"{m['late']:,}", f"{m['rejected']:,}",
                              time.strftime("%H:%M:%S", time.localtime(m["last"])) if m["last"] else "None yet"]
                             for m in s["machines"]])

    def odds(self, rate):
        """How often the machines should find a block, at today's network speed."""
        network = self.network_speed
        if not rate or not network:
            return ""
        share = min(1.0, rate / max(network, rate))
        every = starlingcoin.BLOCK_SECONDS / share
        if share > 0.9:
            return "Your machines are nearly all of the network's mining power, so they'll find most blocks."
        return (f"Your machines are about {share:.1%} of the network's mining power, so expect a block about every "
                f"{in_words(every)}, or around {86400 / every:,.0f} a day. It's down to luck, so some gaps will be "
                f"much longer.{' Your computer is being kept awake so they can keep mining.' if self.awake else ''}")

    def notice_found(self, found, height):
        """Pop up a message when this wallet finds a block."""
        if self.found_seen is not None and found > self.found_seen and self.tray:
            self.tray.showMessage(TITLE, f"You found block {height:,}. The coins can be spent after "
                                         f"{starlingcoin.MATURITY} more blocks.", app_icon(), 10000)
        self.found_seen = found

    def build_network(self, box):
        self.network_rate = label("", "figure")
        box.addWidget(self.network_rate)
        self.network_note = label(look="soft")
        box.addWidget(self.network_note)
        box.addSpacing(8)
        self.supply = label()
        box.addWidget(self.supply)
        box.addSpacing(10)
        box.addWidget(label("Connected nodes", "head"))
        self.peers = label(select=True)
        box.addWidget(self.peers)
        box.addSpacing(14)
        box.addWidget(label("Latest blocks", "head"))
        self.blocks = table(["Block", "Hash", "Transactions", "Found"], 1)
        box.addWidget(self.blocks, 1)

    def build_explorer(self, box):
        self.explorer = explorer.Explorer(self.chain)
        self.trail, self.shown, self.exploring, self.asked, self.explored_at = [None], None, False, 0, None
        self.look_for = QLineEdit()
        self.look_for.setPlaceholderText("Block number, block or payment ID, or address")
        self.look_for.setAccessibleName("Search the chain")
        self.look_for.returnPressed.connect(self.explore_search)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self.look_for, 1)
        row.addWidget(button("Search", self.explore_search, "main"))
        box.addLayout(row)
        self.explore_message = label()
        box.addWidget(self.explore_message)
        self.explore_title = label("Latest blocks", "head")
        self.back = button("Back", self.explore_back)
        self.newest = button("Latest blocks", lambda: self.explore(None))
        self.who = button("Miners", lambda: self.explore("miners:"))
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self.explore_title, 1)
        row.addWidget(self.back)
        row.addWidget(self.who)
        row.addWidget(self.newest)
        box.addLayout(row)
        self.facts = QLabel()
        self.facts.setTextFormat(Qt.RichText)
        self.facts.setWordWrap(True)
        self.facts.setTextInteractionFlags(Qt.TextBrowserInteraction | Qt.TextSelectableByKeyboard)
        self.facts.linkActivated.connect(self.explore)
        self.facts.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        box.addWidget(self.facts)
        self.results = table(["Block"], 0)
        self.results.setAccessibleName("Explorer results. Press Enter to open a row.")
        self.results.setSelectionMode(QAbstractItemView.SingleSelection)
        self.results.cellClicked.connect(lambda y, _: self.explore_row(y))
        for key in (Qt.Key_Return, Qt.Key_Enter):
            press = QShortcut(QKeySequence(key), self.results, lambda: self.explore_row(self.results.currentRow()))
            press.setContext(Qt.WidgetShortcut)     # or it takes Enter from every other page
        box.addWidget(self.results, 1)
        self.results_gap = QWidget()
        box.addWidget(self.results_gap, 1)
        self.newer = button("Newer", lambda: self.explore(self.shown["newer"]))
        self.older = button("Older", lambda: self.explore(self.shown["older"]))
        box.addLayout(in_row(self.newer, self.older))
        self.show_found(self.explorer.blocks())

    def build_settings(self, box):
        def section(title, text, *buttons):
            box.addWidget(label(title, "head"))
            box.addWidget(label(text))
            box.addSpacing(4)
            box.addLayout(in_row(*buttons))
            box.addSpacing(18)
        self.theme_button = button("", self.change_theme)
        section("Appearance", "Choose how the wallet looks.", self.theme_button)
        section("Back up your wallet", "Your 12-word recovery phrase is the most important thing to keep safe. "
                "A copy of the wallet file also works, but only with its password.",
                button("Show recovery phrase", self.show_phrase), button("Save wallet file", self.save_copy))
        box.addWidget(label("About", "head"))
        box.addWidget(label(f"{TITLE} {starlingcoin.VERSION}. Experimental software with no independent security audit.\n"
                            f"Network: {starlingcoin.NETWORK}\nYour files: {os.path.abspath(self.folder)}\n"
                            f"{starlingcoin.DISCLAIMER}\n"
                            "Uses Qt and PySide6 under the LGPL v3.", select=True))
        self.settings_message = label()
        box.addWidget(self.settings_message)
        box.addStretch()
        self.name_theme_button()

    # -- keeping the screen up to date
    def watch(self):
        while not self.stopping.is_set():
            try:
                self.updated.emit(self.view.status())
            except RuntimeError:
                return                  # the window has gone
            self.stopping.wait(1)

    def show_status(self, s):
        ticker = s["ticker"]
        self.balance.setText(s["balance"])
        self.available.setText(f"You have {s['balance']} {ticker} ready to spend.")
        track = s["track"]
        self.maturing.setText(f"{s['maturing']} {ticker} still maturing" if track else "Nothing maturing")
        self.track.show_checks(track)
        if track:
            left = starlingcoin.MATURITY - max(track)
            self.next_ready.setText(f"Next {s['next_amount']} {ticker} ready in {left} {'block' if left == 1 else 'blocks'}, "
                                    f"about {in_words(left * starlingcoin.BLOCK_SECONDS)} of mining.")
        else:
            self.next_ready.setText(f"Mined coins can be spent after {starlingcoin.MATURITY} blocks.")
        if self.address.text() != s["address"]:
            self.address.setText(s["address"])
            self.address.setCursorPosition(0)
            self.qr.show_text(s["address"])
        rows = [[kind, amount, state, other, time.strftime("%d %b %Y %H:%M", time.localtime(when)) if when else ""]
                for kind, state, amount, when, other in s["activity"]]
        fill(self.recent, [[r[0], r[1], r[2], r[4]] for r in rows[:6]])
        fill(self.all_activity, rows)
        for w, shown in ((self.no_recent, not rows), (self.filler, not rows), (self.recent, bool(rows))):
            w.setVisible(shown)

        rate = s["rate"]
        for w, text in zip((self.rate, self.rate_unit), starlingcoin.format_speed(rate).split()):
            w.setText(text)
        self.chart.add(rate)
        self.difficulty.setText(f"{s['difficulty']:,}")
        self.reward.setText(f"{s['reward']} {ticker}")
        self.found.setText(f"{s['found']:,}")
        self.name_mine_button()
        if s["mining"] and s["blocked"]:
            text = s["blocked"]
            if "connect" in text:
                text += " To mine on your own, close the wallet and start it with --solo."
            say(self.mine_message, text, "bad")
        elif s["mining"] and rate:
            say(self.mine_message, f"At this speed, you'd find a block about every {in_words(s['difficulty'] / rate)} on average.")
        else:
            say(self.mine_message, "Starting..." if s["mining"] else "")

        live = sum(state == "connected" for _, state in s["peers"])
        busy = [state for _, state in s["peers"] if state.startswith("downloading")]
        self.side_mining.setText(f"Mining at {starlingcoin.format_speed(rate)}" if rate else "Not mining")
        self.side_peers.setText("1 connection" if live == 1 else f"{live} connections")
        self.side_block.setText(busy[0].capitalize() if busy else f"Block {s['height']:,}")
        self.network_speed = s["network_rate"]
        if starlingcoin.ASIC_MINING:
            self.show_machines()
        self.notice_found(s["found"] + self.stratum.status()["found"], s["height"])
        update = s.get("update")
        self.update_note.setVisible(bool(update))
        if update:
            self.update_note.setText(f'Version {html.escape(update)} is out. Download it from '
                                     f'<a href="{starlingcoin.RELEASES_URL}" style="color:{theme["main"]}">'
                                     f'{starlingcoin.RELEASES_URL.split("//")[1]}</a>, then close this one and open the new one.')
        network = s["network_rate"]
        self.network_rate.setText("Network speed: " + ("not enough blocks yet" if network is None
                                                       else starlingcoin.format_speed(network)))
        self.network_note.setText(f"An estimate for all miners together, based on the last {starlingcoin.SPEED_BLOCKS} blocks. "
                                  "It can be off by about a quarter, and takes a few minutes to catch up with changes.")
        self.supply.setText(f"Block {s['height']:,}. {s['supply']} {ticker} in existence. "
                            f"Payments waiting: {s['waiting']}."
                            + (f" Blocks up to {s['checkpoint']:,} are final, because the project has signed them."
                               if s["checkpoint"] else ""))
        self.peers.setText("\n".join(f"{p}: {state}" for p, state in s["peers"]) or "No nodes to connect to yet.")
        fill(self.blocks, [[f"{b['height']:,}", b["hash"], b["txs"],
                            time.strftime("%d %b %H:%M:%S", time.localtime(b["time"]))] for b in s["blocks"]])

        if self.explored_at != (s["height"], s["blocks"][0]["hash"], s["waiting"], s["checkpoint"]):
            self.explored_at = (s["height"], s["blocks"][0]["hash"], s["waiting"], s["checkpoint"])
            if self.results.isVisible():
                self.explore(self.trail[-1], again=True)

    # -- explorer
    def explore(self, place, again=False, back=False):
        """Show a link, or the blocks from a height down. None means the latest blocks."""
        if again and self.exploring:
            self.explored_at = None     # busy, so try again at the next status update
            return
        self.exploring = True
        self.asked += 1                 # only the newest request counts, so a click beats a refresh
        mine = self.asked

        def done(page):
            if mine != self.asked:
                return
            self.exploring = False
            if back:
                self.trail.pop()
            elif not again:
                self.trail = self.trail[-49:] + [place]
            if not again:
                say(self.explore_message, "")
            self.show_found(page, keep=again)

        def failed(text):
            if mine != self.asked:
                return
            self.exploring = False
            say(self.explore_message, text, "bad")
        self.tasks.run(lambda: self.explorer.open(place) if isinstance(place, str) else self.explorer.blocks(place),
                       done, failed)

    def explore_back(self):
        if len(self.trail) > 1:
            self.explore(self.trail[-2], back=True)

    def explore_row(self, y):
        link = self.shown["rows"][y][1] if 0 <= y < len(self.shown["rows"]) else None
        if link:
            self.explore(link)

    def explore_search(self):
        text = self.look_for.text()
        if text.strip():
            say(self.explore_message, "Searching...")
            self.tasks.run(lambda: self.explorer.search(text), self.explore,
                           lambda problem: say(self.explore_message, problem, "bad"))

    def show_found(self, page, keep=False):
        self.shown = page
        self.explore_title.setText(page["title"])
        self.back.setVisible(len(self.trail) > 1)
        self.newest.setVisible(self.trail[-1] is not None)
        self.who.setVisible(self.trail[-1] != "miners:")

        def value(v):
            return time.strftime("%d %b %Y %H:%M:%S", time.localtime(v)) if type(v) is int and v > 10 ** 9 else (
                "" if v is None else str(v))
        lines = []
        for name, v, link in page["facts"]:
            text = html.escape(value(v))
            if len(text) > 60:          # somewhere to wrap in a narrow window
                text = text[:32] + "&#8203;" + text[32:]
            if link:
                text = f'<a href="{html.escape(link)}" style="color:{theme["main"]}">{text}</a>'
            lines.append(f'<tr><td style="color:{theme["soft"]};padding:3px 24px 3px 0">{html.escape(name)}</td>'
                         f'<td style="padding:3px 0">{text}</td></tr>')
        self.facts.setText(f"<table cellspacing=0>{''.join(lines)}</table>" if lines else "")
        self.facts.setVisible(bool(lines))
        columns, w = page["columns"], self.results
        if w.hasFocus() and not columns:
            self.back.setFocus()        # or the focus would jump to the menu
        w.setVisible(bool(columns))
        self.results_gap.setVisible(not columns)
        if columns and [w.horizontalHeaderItem(i).text() for i in range(w.columnCount())] != columns:
            w.setRowCount(0)
            w.setColumnCount(len(columns))
            w.setHorizontalHeaderLabels(columns)
            wide = {"Mined by", "From", "To", "Other address"}
            for i, name in enumerate(columns):
                w.horizontalHeader().setSectionResizeMode(
                    i, QHeaderView.Stretch if name in wide else QHeaderView.ResizeToContents)
        fill(w, [[value(c) for c in cells] for cells, _ in page["rows"]])
        if not keep:
            w.clearSelection()
            w.scrollToTop()
        for b, way in ((self.newer, "newer"), (self.older, "older")):
            b.setVisible("older" in page)
            b.setEnabled(page.get(way) is not None)

    # -- actions
    def send(self):
        if not self.send_button.isEnabled():
            return
        to, amount, fee, password = (w.text() for w in (self.to, self.amount, self.fee, self.password))
        try:                            # check before asking, so typing mistakes show up first
            if not starlingcoin.is_address(to.strip()):
                raise starlingcoin.Invalid("That address isn't valid. Check for a typo.")
            units, fee_units = starlingcoin.parse_amount(amount), starlingcoin.parse_amount(fee)
        except starlingcoin.Invalid as e:
            return say(self.send_message, str(e), "bad")
        question = (f"Send {starlingcoin.format_amount(units)} {starlingcoin.TICKER} plus a "
                    f"{starlingcoin.format_amount(fee_units)} fee to\n{to.strip()}?\n\nPayments can't be cancelled.")
        if QMessageBox.question(self, "Confirm payment", question) != QMessageBox.Yes:
            return
        self.password.clear()
        self.send_button.setEnabled(False)
        say(self.send_message, "Working...")

        def done(_):
            self.send_button.setEnabled(True)
            self.amount.clear()
            self.to.clear()
            say(self.send_message, "Sent. It will be confirmed in the next block.", "good")

        def failed(text):
            self.send_button.setEnabled(True)
            say(self.send_message, text, "bad")
        self.tasks.run(lambda: starlingcoin.send_payment(self.chain, self.wallet, to, amount, fee, password),
                       done, failed)

    def copy_address(self):
        QApplication.clipboard().setText(self.address.text())
        self.copy_button.setText("Copied")
        QTimer.singleShot(1800, lambda: self.copy_button.setText("Copy address"))

    def toggle_mining(self):
        if self.miner.wanted.is_set():
            self.miner.wanted.clear()
        else:
            self.miner.wanted.set()
        self.name_mine_button()

    def name_mine_button(self):
        on = self.miner.wanted.is_set()
        if self.mine_button.text() != ("Stop mining" if on else "Start mining"):
            self.mine_button.setText("Stop mining" if on else "Start mining")
            self.mine_button.setProperty("look", "" if on else "main")
            self.mine_button.style().unpolish(self.mine_button)
            self.mine_button.style().polish(self.mine_button)

    def remember(self, **changes):
        save_settings(self.folder, {**load_settings(self.folder), **changes})

    def show_cores(self, count):
        self.cores_text.setText(f"Processor cores to use: {count} of {mining.available_cores()}")

    def change_cores(self, count):
        self.miner.set_cores(count)
        self.show_cores(count)
        self.remember(cores=count)

    def name_theme_button(self):
        dark = theme["back"] == THEMES["dark"]["back"]
        self.theme_button.setText("Switch to light" if dark else "Switch to dark")

    def change_theme(self):
        name = "light" if theme["back"] == THEMES["dark"]["back"] else "dark"
        use_theme(name)
        self.draw_icons()
        self.show_found(self.shown, keep=True)
        self.name_theme_button()
        self.remember(theme=name)

    def save_copy(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save a copy of the wallet file", "wallet-backup.json",
                                              "Wallet files (*.json)")
        if path:
            try:
                shutil.copyfile(self.wallet.path, path)
                say(self.settings_message, "Wallet file saved. You'll still need its password.", "good")
            except (OSError, shutil.SameFileError) as e:
                say(self.settings_message, f"Couldn't save the file: {e}", "bad")

    def show_phrase(self):
        password, ok = QInputDialog.getText(self, "Show recovery phrase",
                                            "Make sure nobody can see your screen.\n\nWallet password:",
                                            QLineEdit.Password)
        if ok:
            self.tasks.run(lambda: self.wallet.reveal(password),
                           lambda phrase: QMessageBox.information(self, "Recovery phrase", phrase),
                           lambda text: say(self.settings_message, text, "bad"))

    def closeEvent(self, event):
        self.hide()
        if self.tray:
            self.tray.hide()
        keep_awake(False)
        self.miner.wanted.clear()
        self.stratum.stop()
        self.stopping.set()
        self.chain.close()
        event.accept()


def main():
    p = argparse.ArgumentParser(description=f"{TITLE} desktop wallet")
    p.add_argument("--data", default=starlingcoin.default_folder(), help="folder for the wallet and blocks")
    p.add_argument("--peer", action="append", default=[], metavar="HOST:PORT", help="extra node to connect to")
    p.add_argument("--share", action="store_true", help="accept connections from other computers")
    p.add_argument("--p2p-port", type=int, default=starlingcoin.DEFAULT_PORT, help="port used with --share")
    p.add_argument("--solo", action="store_true", help="allow mining with no other nodes connected")
    p.add_argument("--lan", action="store_true", help="allow private addresses, for testing at home")
    p.add_argument("--cores", type=int, help="processor cores to mine with")
    args, rest = p.parse_known_args()

    sys.setswitchinterval(0.001)        # keeps the window smooth while mining
    app = QApplication([sys.argv[0], *rest])
    app.setApplicationName(TITLE)
    app.setStyle("Fusion")
    app.setWindowIcon(app_icon())
    use_theme("light" if load_settings(args.data).get("theme") == "light" else "dark")
    tasks = Tasks()
    try:
        folder_lock = starlingcoin.lock_folder(args.data)
        wallet = starlingcoin.Wallet(args.data)
    except (starlingcoin.Invalid, OSError, ValueError) as e:
        QMessageBox.critical(None, TITLE, str(e))
        return 1
    if not wallet.address and SetupDialog(wallet, tasks).exec() != QDialog.Accepted:
        return 0

    waiting = QProgressDialog("Loading blocks...", "", 0, 0)
    waiting.setCancelButton(None)
    waiting.setWindowTitle(TITLE)
    waiting.setMinimumDuration(500)
    parts = {}

    def opened(chain):
        waiting.reset()
        try:
            network = starlingcoin.Network(chain, starlingcoin.read_seeds() + args.peer, args.data,
                                       args.p2p_port, args.share, args.lan)
            if args.share:
                server = starlingcoin.Server(("0.0.0.0", args.p2p_port), starlingcoin.JsonHandler)
                server.network = network
                server.RequestHandlerClass = starlingcoin.p2p_handler(chain, network)
                threading.Thread(target=server.serve_forever, daemon=True).start()
        except (ValueError, OSError) as e:
            return failed(f"Couldn't start the network: {e}")
        threading.Thread(target=network.run, daemon=True).start()
        cores = args.cores or load_settings(args.data).get("cores", 1)
        miner = starlingcoin.Miner(chain, wallet, network, args.solo, cores if type(cores) is int else 1)
        miner.start()
        parts["window"] = MainWindow(chain, wallet, miner, network, args.data, tasks)
        parts["window"].show()
        app.setQuitOnLastWindowClosed(True)

    def failed(text):
        waiting.reset()
        QMessageBox.critical(None, TITLE, text)
        app.exit(1)

    app.setQuitOnLastWindowClosed(False)
    QTimer.singleShot(0, lambda: tasks.run(lambda: starlingcoin.Chain(args.data), opened, failed))
    code = app.exec()
    folder_lock.close()
    return code

