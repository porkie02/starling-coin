"""Desktop wallet for the test network, built with Qt."""
import argparse
import json
import os
import shutil
import sys
import threading
import time

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFontDatabase, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QFileDialog, QFormLayout,
    QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMainWindow,
    QMessageBox, QPlainTextEdit, QProgressDialog, QPushButton, QSpinBox, QStackedWidget, QTableWidget,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

import mining
import sterling

TITLE = f"{sterling.NAME} test network"
COLUMNS = {"activity": ["Date", "Type", "Address", "State", f"Amount ({sterling.TICKER})"],
           "blocks": ["Block", "Hash", "Transactions", "Found"]}


def make_icon(size=256):
    """An original coin icon, drawn here so no image files are needed."""
    picture = QPixmap(size, size)
    picture.fill(Qt.transparent)
    p = QPainter(picture)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#0b5c63"))
    p.drawEllipse(size * .04, size * .04, size * .92, size * .92)
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor("#8fe0e0"), size * .035))
    p.drawEllipse(size * .13, size * .13, size * .74, size * .74)
    p.setPen(Qt.NoPen)          # three linked blocks climbing across the coin
    for i, shade in enumerate(("#8fe0e0", "#c9f2f0", "#ffffff")):
        p.setBrush(QColor(shade))
        p.drawRoundedRect(size * (.25 + .175 * i), size * (.555 - .13 * i), size * .15, size * .15,
                          size * .03, size * .03)
    p.end()
    return picture


def load_settings(folder):
    try:
        with open(os.path.join(folder, "settings.json"), encoding="utf-8") as f:
            settings = json.load(f)
        return settings if isinstance(settings, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(folder, settings):
    try:
        sterling.write_private(os.path.join(folder, "settings.json"), json.dumps(settings).encode())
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
            except sterling.Invalid as e:
                value, callback = str(e), failed
            except Exception as e:
                value, callback = f"Something went wrong: {e}", failed
            self.finished.emit(callback, value)
        threading.Thread(target=go, daemon=True).start()


def label(text="", bold=False, size=0, select=False):
    w = QLabel(text)
    w.setTextFormat(Qt.PlainText)
    w.setWordWrap(True)
    font = w.font()
    font.setBold(bold)
    if size:
        font.setPointSizeF(font.pointSizeF() * size)
    w.setFont(font)
    if select:
        w.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
    return w


def password_box():
    w = QLineEdit()
    w.setEchoMode(QLineEdit.Password)
    return w


def table(kind, stretch):
    w = QTableWidget(0, len(COLUMNS[kind]))
    w.setHorizontalHeaderLabels(COLUMNS[kind])
    w.setEditTriggers(QAbstractItemView.NoEditTriggers)
    w.setSelectionBehavior(QAbstractItemView.SelectRows)
    w.setAlternatingRowColors(True)
    w.verticalHeader().hide()
    w.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    w.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.Stretch)
    return w


def fill(w, rows, right=()):
    if w.property("rows") == repr(rows):
        return
    w.setProperty("rows", repr(rows))
    w.setRowCount(len(rows))
    for y, row in enumerate(rows):
        for x, text in enumerate(row):
            item = QTableWidgetItem(str(text))
            item.setToolTip(str(text))
            if x in right:
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            w.setItem(y, x, item)


class SetupDialog(QDialog):
    """First run: create a wallet and check the phrase was written down, or restore one."""

    def __init__(self, wallet, tasks, parent=None):
        super().__init__(parent)
        self.wallet, self.tasks, self.check = wallet, tasks, []
        self.setWindowTitle(f"Set up your wallet - {TITLE}")
        self.setMinimumWidth(560)
        self.pages = QStackedWidget()
        layout = QVBoxLayout(self)
        layout.addWidget(label("Test network. These coins have no value.", bold=True))
        layout.addWidget(self.pages)
        self.message = label()
        self.message.setMinimumHeight(40)
        layout.addWidget(self.message)

        # page 0: create or restore
        tabs = QTabWidget()
        create, form = QWidget(), QFormLayout()
        self.new1, self.new2 = password_box(), password_box()
        form.addRow("Password (10 characters or more)", self.new1)
        form.addRow("Type it again", self.new2)
        self.create_button = QPushButton("Create wallet")
        self.create_button.clicked.connect(self.create)
        form.addRow(self.create_button)
        create.setLayout(form)
        tabs.addTab(create, "Create a new wallet")
        restore, form = QWidget(), QFormLayout()
        self.phrase = QPlainTextEdit()
        self.phrase.setTabChangesFocus(True)
        self.phrase.setMaximumHeight(70)
        self.old1 = password_box()
        form.addRow("12-word recovery phrase", self.phrase)
        form.addRow("New password (10 characters or more)", self.old1)
        self.restore_button = QPushButton("Restore wallet")
        self.restore_button.clicked.connect(self.restore)
        form.addRow(self.restore_button)
        restore.setLayout(form)
        tabs.addTab(restore, "Restore a wallet")
        self.pages.addWidget(tabs)

        # page 1: show the phrase
        page, box = QWidget(), QVBoxLayout()
        box.addWidget(label("Write down your recovery phrase", bold=True, size=1.2))
        box.addWidget(label("These 12 words are the only way to get your wallet back if you lose this "
                            "computer or forget your password. Write them on paper, in order. Anyone who "
                            "has them can take your coins, so never send them to anyone."))
        self.words = [label(size=1.15, bold=True) for _ in range(12)]
        grid = QGridLayout()
        for i, w in enumerate(self.words):
            grid.addWidget(w, i % 4, i // 4)
        box.addLayout(grid)
        self.written = QPushButton("I've written them down")
        self.written.clicked.connect(self.ask)
        box.addWidget(self.written)
        page.setLayout(box)
        self.pages.addWidget(page)

        # page 2: check it
        page, box = QWidget(), QVBoxLayout()
        box.addWidget(label("Type these words from your copy", bold=True, size=1.2))
        form = QFormLayout()
        self.answer_labels = [QLabel() for _ in range(3)]
        self.answers = [QLineEdit() for _ in range(3)]
        for pair in zip(self.answer_labels, self.answers):
            form.addRow(*pair)
        box.addLayout(form)
        self.finish_button = QPushButton("Finish")
        self.finish_button.clicked.connect(self.finish)
        back = QPushButton("Show the words again")
        back.clicked.connect(lambda: self.show_page(1))
        row = QHBoxLayout()
        row.addWidget(self.finish_button)
        row.addWidget(back)
        box.addLayout(row)
        box.addStretch()
        page.setLayout(box)
        self.pages.addWidget(page)

    def show_page(self, number):
        self.message.clear()
        self.pages.setCurrentIndex(number)

    def work(self, button, job, done):
        button.setEnabled(False)
        self.message.setText("Working...")

        def finished(value):
            button.setEnabled(True)
            self.message.clear()
            done(value)

        def failed(text):
            button.setEnabled(True)
            self.message.setText(text)
        self.tasks.run(job, finished, failed)

    def create(self):
        if self.new1.text() != self.new2.text():
            return self.message.setText("The passwords don't match.")
        password = self.new1.text()
        self.work(self.create_button, lambda: self.wallet.begin(password), self.created)

    def created(self, result):
        self.new1.clear()
        self.new2.clear()
        for i, (w, word) in enumerate(zip(self.words, result["phrase"].split()), 1):
            w.setText(f"{i}.  {word}")
        self.check = result["check"]
        for w, number in zip(self.answer_labels, self.check):
            w.setText(f"Word {number}")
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


class MainWindow(QMainWindow):
    updated = Signal(object)

    def __init__(self, chain, wallet, miner, network, folder, tasks):
        super().__init__()
        self.chain, self.wallet, self.miner, self.network = chain, wallet, miner, network
        self.folder, self.tasks = folder, tasks
        self.view = sterling.View(chain, wallet, miner, network, rows=500)
        self.setWindowTitle(TITLE)
        self.resize(900, 620)

        centre, layout = QWidget(), QVBoxLayout()
        banner = QLabel("Test network. These coins have no value, and the network may be reset at any time.")
        banner.setWordWrap(True)
        banner.setStyleSheet("background: #fff3d1; color: #4d3b00; padding: 8px 12px; border-radius: 4px;")
        layout.addWidget(banner)
        self.tabs = QTabWidget()
        for name, build in (("Overview", self.build_overview), ("Send", self.build_send),
                            ("Receive", self.build_receive), ("Transactions", self.build_activity),
                            ("Mining", self.build_mining), ("Network", self.build_network)):
            page = QWidget()
            page.setLayout(build())
            self.tabs.addTab(page, name)
        layout.addWidget(self.tabs)
        centre.setLayout(layout)
        self.setCentralWidget(centre)
        self.sync_text, self.peer_text = QLabel(), QLabel()
        self.statusBar().addWidget(self.sync_text, 1)
        self.statusBar().addPermanentWidget(self.peer_text)
        self.build_menu()

        self.updated.connect(self.show_status, Qt.QueuedConnection)
        self.stopping = threading.Event()
        threading.Thread(target=self.watch, daemon=True).start()

    # -- screens
    def build_menu(self):
        menu = self.menuBar().addMenu("&File")
        for text, action in (("&Save a copy of the wallet file...", self.save_copy),
                             ("Show &recovery phrase...", self.show_phrase),
                             ("&Quit", self.close)):
            item = QAction(text, self)
            item.triggered.connect(action)
            menu.addAction(item)
        item = QAction("&About", self)
        item.triggered.connect(self.about)
        self.menuBar().addMenu("&Help").addAction(item)

    def build_overview(self):
        box = QVBoxLayout()
        group, grid = QGroupBox("Balance"), QGridLayout()
        self.balance = label("...", bold=True, size=2.2, select=True)
        self.maturing = label("...", size=1.15)
        grid.addWidget(QLabel("Ready to spend"), 0, 0)
        grid.addWidget(self.balance, 1, 0)
        grid.addWidget(QLabel("Still maturing"), 0, 1)
        grid.addWidget(self.maturing, 1, 1)
        grid.addWidget(label(f"Mined coins can be spent after {sterling.MATURITY} blocks."), 2, 0, 1, 2)
        group.setLayout(grid)
        box.addWidget(group)
        box.addWidget(label("Latest transactions", bold=True))
        self.recent = table("activity", 2)
        box.addWidget(self.recent)
        return box

    def build_send(self):
        box, form = QVBoxLayout(), QFormLayout()
        self.to, self.amount, self.fee, self.password = QLineEdit(), QLineEdit(), QLineEdit("0.01"), password_box()
        self.to.setPlaceholderText("ST...")
        form.addRow("Pay to", self.to)
        form.addRow(f"Amount ({sterling.TICKER})", self.amount)
        form.addRow(f"Miner fee ({sterling.TICKER})", self.fee)
        form.addRow("Wallet password", self.password)
        box.addLayout(form)
        self.send_button = QPushButton("Send")
        self.send_button.clicked.connect(self.send)
        row = QHBoxLayout()
        row.addWidget(self.send_button)
        row.addStretch()
        box.addLayout(row)
        self.send_message = label(select=True)
        box.addWidget(self.send_message)
        box.addStretch()
        return box

    def build_receive(self):
        box = QVBoxLayout()
        box.addWidget(label("Your address", bold=True, size=1.2))
        box.addWidget(label("Share this address to receive coins. It's safe to give to anyone."))
        self.address = QLineEdit()
        self.address.setReadOnly(True)
        self.address.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        box.addWidget(self.address)
        copy = QPushButton("Copy address")
        copy.clicked.connect(self.copy_address)
        row = QHBoxLayout()
        row.addWidget(copy)
        row.addStretch()
        box.addLayout(row)
        box.addStretch()
        return box

    def build_activity(self):
        box = QVBoxLayout()
        self.all_activity = table("activity", 2)
        box.addWidget(self.all_activity)
        return box

    def build_mining(self):
        box = QVBoxLayout()
        self.rate = label("0", bold=True, size=2.2)
        box.addWidget(self.rate)
        form = QFormLayout()
        self.difficulty, self.reward, self.found = QLabel(), QLabel(), QLabel()
        form.addRow("Average hashes per block:", self.difficulty)
        form.addRow("Reward for next block:", self.reward)
        form.addRow("Blocks you found this session:", self.found)
        most = mining.available_cores()
        self.cores = QSpinBox()
        self.cores.setRange(1, most)
        self.cores.setValue(self.miner.cores)
        self.cores.setSuffix(f" of {most}")
        self.cores.setFixedWidth(130)
        self.cores.valueChanged.connect(self.change_cores)
        form.addRow("Processor cores to use:", self.cores)
        box.addLayout(form)
        self.mine_button = QPushButton("Start mining")
        self.mine_button.clicked.connect(self.toggle_mining)
        row = QHBoxLayout()
        row.addWidget(self.mine_button)
        row.addStretch()
        box.addLayout(row)
        self.mine_message = label()
        box.addWidget(self.mine_message)
        box.addWidget(label(
            "More cores mean more hashes, but also more heat, noise and electricity. "
            "Leave one or two free if you're using the computer. The difficulty adjusts to the "
            "whole network, so blocks still settle at about one every 30 seconds."))
        box.addStretch()
        return box

    def build_network(self):
        box = QVBoxLayout()
        self.supply = label()
        box.addWidget(self.supply)
        box.addWidget(label("Connected nodes", bold=True))
        self.peers = QPlainTextEdit()
        self.peers.setReadOnly(True)
        self.peers.setMaximumHeight(110)
        box.addWidget(self.peers)
        box.addWidget(label("Latest blocks", bold=True))
        self.blocks = table("blocks", 1)
        box.addWidget(self.blocks)
        return box

    # -- keeping the screen up to date
    def watch(self):
        while not self.stopping.is_set():
            try:
                self.updated.emit(self.view.status())
            except RuntimeError:
                return                  # the window has gone
            self.stopping.wait(1)

    def show_status(self, s):
        self.status = s
        ticker = s["ticker"]
        self.balance.setText(f"{s['balance']} {ticker}")
        self.maturing.setText(f"{s['maturing']} {ticker}")
        if self.address.text() != s["address"]:
            self.address.setText(s["address"])
        rows = [[time.strftime("%d %b %Y %H:%M", time.localtime(when)) if when else "", kind, other, state, amount]
                for kind, state, amount, when, other in s["activity"]]
        fill(self.recent, rows[:8], right=(4,))
        fill(self.all_activity, rows, right=(4,))
        self.rate.setText(f"{s['rate']:,} hashes a second")
        self.difficulty.setText(f"{s['difficulty']:,}")
        self.reward.setText(f"{s['reward']} {ticker}")
        self.found.setText(f"{s['found']:,}")
        self.mine_button.setText("Stop mining" if s["mining"] else "Start mining")
        self.mine_message.setText(s["blocked"] or "" if s["mining"] else "")
        live = sum(state == "connected" for _, state in s["peers"])
        busy = [state for _, state in s["peers"] if state.startswith("downloading")]
        self.sync_text.setText(busy[0].capitalize() if busy else f"Block {s['height']:,}")
        self.peer_text.setText("1 connection" if live == 1 else f"{live} connections")
        self.supply.setText(f"Block {s['height']:,}. {s['supply']} {ticker} in existence. "
                            f"Payments waiting: {s['waiting']}.")
        peers = "\n".join(f"{p}: {state}" for p, state in s["peers"]) or "No nodes to connect to yet."
        if self.peers.toPlainText() != peers:
            self.peers.setPlainText(peers)
        fill(self.blocks, [[f"{b['height']:,}", b["hash"], b["txs"],
                            time.strftime("%d %b %H:%M:%S", time.localtime(b["time"]))] for b in s["blocks"]])

    # -- actions
    def send(self):
        to, amount, fee, password = (w.text() for w in (self.to, self.amount, self.fee, self.password))
        try:                            # check before asking, so typing mistakes show up first
            if not sterling.is_address(to.strip()):
                raise sterling.Invalid("That address isn't valid. Check for a typo.")
            units, fee_units = sterling.parse_amount(amount), sterling.parse_amount(fee)
        except sterling.Invalid as e:
            return self.send_message.setText(str(e))
        question = (f"Send {sterling.format_amount(units)} {sterling.TICKER} plus a "
                    f"{sterling.format_amount(fee_units)} fee to\n{to.strip()}?\n\nPayments can't be cancelled.")
        if QMessageBox.question(self, "Confirm payment", question) != QMessageBox.Yes:
            return
        self.password.clear()
        self.send_button.setEnabled(False)
        self.send_message.setText("Working...")

        def done(_):
            self.send_button.setEnabled(True)
            self.amount.clear()
            self.to.clear()
            self.send_message.setText("Sent. It will be confirmed in the next block.")

        def failed(text):
            self.send_button.setEnabled(True)
            self.send_message.setText(text)
        self.tasks.run(lambda: sterling.send_payment(self.chain, self.wallet, to, amount, fee, password),
                       done, failed)

    def copy_address(self):
        QApplication.clipboard().setText(self.address.text())
        self.statusBar().showMessage("Address copied", 2000)

    def toggle_mining(self):
        if self.miner.wanted.is_set():
            self.miner.wanted.clear()
        else:
            self.miner.wanted.set()
        self.mine_button.setText("Stop mining" if self.miner.wanted.is_set() else "Start mining")

    def change_cores(self, count):
        self.miner.set_cores(count)
        save_settings(self.folder, {**load_settings(self.folder), "cores": count})

    def save_copy(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save a copy of the wallet file", "wallet-backup.json",
                                              "Wallet files (*.json)")
        if path:
            try:
                shutil.copyfile(self.wallet.path, path)
                self.statusBar().showMessage("Wallet file saved. You'll still need its password.", 5000)
            except (OSError, shutil.SameFileError) as e:
                QMessageBox.warning(self, TITLE, f"Couldn't save the file: {e}")

    def show_phrase(self):
        password, ok = QInputDialog.getText(self, "Show recovery phrase",
                                            "Make sure nobody can see your screen.\n\nWallet password:",
                                            QLineEdit.Password)
        if ok:
            self.tasks.run(lambda: self.wallet.reveal(password),
                           lambda phrase: QMessageBox.information(self, "Recovery phrase", phrase),
                           lambda text: QMessageBox.warning(self, "Recovery phrase", text))

    def about(self):
        QMessageBox.about(self, f"About {TITLE}",
                          f"<b>{TITLE}</b> {sterling.VERSION}<br>Network: {sterling.NETWORK}<br><br>"
                          "Test software with no independent security audit. The coins have no value.<br><br>"
                          f"Your wallet and blocks are in:<br>{self.folder}<br><br>"
                          "Uses Qt and PySide6 under the LGPL v3.")

    def closeEvent(self, event):
        self.hide()
        self.miner.wanted.clear()
        self.stopping.set()
        self.chain.close()
        event.accept()


def main():
    p = argparse.ArgumentParser(description=f"{TITLE} desktop wallet")
    p.add_argument("--data", default=sterling.default_folder(), help="folder for the wallet and blocks")
    p.add_argument("--peer", action="append", default=[], metavar="HOST:PORT", help="extra node to connect to")
    p.add_argument("--share", action="store_true", help="accept connections from other computers")
    p.add_argument("--p2p-port", type=int, default=sterling.DEFAULT_PORT, help="port used with --share")
    p.add_argument("--solo", action="store_true", help="allow mining with no other nodes connected")
    p.add_argument("--lan", action="store_true", help="allow private addresses, for testing at home")
    p.add_argument("--cores", type=int, help="processor cores to mine with")
    args, rest = p.parse_known_args()

    sys.setswitchinterval(0.001)        # keeps the window smooth while mining
    app = QApplication([sys.argv[0], *rest])
    app.setApplicationName(TITLE)
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(make_icon()))
    tasks = Tasks()
    try:
        folder_lock = sterling.lock_folder(args.data)
        wallet = sterling.Wallet(args.data)
    except (sterling.Invalid, OSError, ValueError) as e:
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
            network = sterling.Network(chain, sterling.read_seeds() + args.peer, args.data,
                                       args.p2p_port, args.share, args.lan)
            if args.share:
                server = sterling.Server(("0.0.0.0", args.p2p_port), sterling.JsonHandler)
                server.network = network
                server.RequestHandlerClass = sterling.p2p_handler(chain, network)
                threading.Thread(target=server.serve_forever, daemon=True).start()
        except (ValueError, OSError) as e:
            return failed(f"Couldn't start the network: {e}")
        threading.Thread(target=network.run, daemon=True).start()
        cores = args.cores or load_settings(args.data).get("cores", 1)
        miner = sterling.Miner(chain, wallet, network, args.solo, cores if type(cores) is int else 1)
        miner.start()
        parts["window"] = MainWindow(chain, wallet, miner, network, args.data, tasks)
        parts["window"].show()
        app.setQuitOnLastWindowClosed(True)

    def failed(text):
        waiting.reset()
        QMessageBox.critical(None, TITLE, text)
        app.exit(1)

    app.setQuitOnLastWindowClosed(False)
    QTimer.singleShot(0, lambda: tasks.run(lambda: sterling.Chain(args.data), opened, failed))
    code = app.exec()
    folder_lock.close()
    return code

