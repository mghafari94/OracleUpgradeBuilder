"""Desktop user interface (PySide6)."""
from __future__ import annotations

import os
import re
import sys
import traceback
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QFrame, QGridLayout, QInputDialog,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSpinBox,
                               QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from . import __version__
from . import components as comp_mod, detect as detect_mod, icons, steps as plan_mod
from .hosts import HostCfg
from .runner import Runner
from .theme import COLORS, ThemeController
from .tiles import StatTile, Tile, TileGroup, recolor
from .transport import Cancelled, SshTransport

APP = "OracleUpgradeBuilder"
APP_DIR = Path(os.environ.get("APPDATA") or Path.home() / ".config") / APP
NAV = (("Welcome", "detect"), ("Home", "home"), ("1  Server", "server"), ("2  Files", "files"), ("3  Method", "database"),
       ("4  Upgrade", "build"), ("5  Server logs", "monitor"),
       ("6  Components", "check"))
FIELDS = (("address", "Server address"), ("hostname", "Host name of this server"),
          ("primary_hostname", "Primary host name"), ("sid", "ORACLE_SID"),
          ("db_unique_name", "DB unique name"), ("connect_id", "TNS alias for DGMGRL"), ("ntp_server", "NTP server"),
          ("old_home", "12.2 home"), ("new_home", "19c home (new)"), ("grid_home", "Grid home"),
          ("stage_dir", "Staging folder on server"), ("au_dir", "AutoUpgrade folder"), ("name", "Project name"))
MARK = {"": "○", "done": "✔", "failed": "✖", "running": "▶"}


GRP_NOTES = {
    "snapshot": "The snapshot standby keeps its own guaranteed restore point whatever you choose here. It is the way back, "
                "so the upgrade step refuses to run without it.",
    "primary": "PRODUCTION. The plan creates its own guaranteed restore point as the way back and the upgrade step refuses "
               "to run without it. Set the host name of this server to the primary.",
}


def button(text, slot, primary=False):
    b = QPushButton(text)
    if primary:
        b.setObjectName("primary")
    b.clicked.connect(lambda _=False: slot())
    return b


def span(seconds) -> str:
    s = int(seconds)
    return "%02d:%02d:%02d" % (s // 3600, s % 3600 // 60, s % 60)


def file_ok(value):
    if value.startswith("server:"):
        return bool(re.fullmatch(r"server:/[A-Za-z0-9_\-./]+", value))
    return os.path.isfile(value)


class Highlight(QSyntaxHighlighter):
    """Colour errors, warnings and passes in log views."""
    RULES = (("fail", re.compile(r"ORA-\d+|TNS-\d+|DGM-\d+|OUB-ERROR|\bFAIL(ED)?\b|\bERROR\b|SEVERE")),
             ("warn", re.compile(r"WARNING|\bWARN\b|connection lost")),
             ("ok", re.compile(r"\bPASS\b|SUCCESS\b|successfully|exit code 0\b|=== finished")))

    def __init__(self, document, mode):
        super().__init__(document)
        self.mode = mode

    def highlightBlock(self, text):  # noqa: N802
        for key, rx in self.RULES:
            if rx.search(text):
                f = QTextCharFormat()
                f.setForeground(QColor(COLORS[self.mode()][key]))
                self.setFormat(0, len(text), f)
                return


class Worker(QObject):
    line = Signal(str)
    finished = Signal(object, str)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def run(self):
        try:
            self.finished.emit(self.fn(self.line.emit), "")
        except Cancelled:
            self.finished.emit(None, "Stopped waiting. The step keeps running on the server; run it again to re-attach.")
        except Exception as exc:  # noqa: BLE001 - every error is shown to the user
            self.finished.emit(None, str(exc) or type(exc).__name__)


DIALOG_WIDTH = 560


def text_dialog(parent, title: str, message: str):
    """A question with one text box. The width is fixed; a long message continues on the next line."""
    d = QDialog(parent)
    d.setWindowTitle(title)
    box = QVBoxLayout(d)
    box.setContentsMargins(20, 16, 20, 16)
    box.setSpacing(12)
    label = QLabel(message)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    label.setFixedWidth(DIALOG_WIDTH - 40)
    edit = QLineEdit()
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    buttons.accepted.connect(d.accept)
    buttons.rejected.connect(d.reject)
    for w in (label, edit, buttons):
        box.addWidget(w)
    box.setSizeConstraint(QVBoxLayout.SetFixedSize)
    edit.setFocus()
    return d, edit


def ask_text(parent, title: str, message: str):
    d, edit = text_dialog(parent, title, message)
    ok = d.exec() == QDialog.Accepted
    return edit.text(), ok


class HostKeyAsker(QObject):
    ask = Signal(str, str, object)

    def __init__(self, parent):
        super().__init__(parent)
        self.ask.connect(self._show, Qt.BlockingQueuedConnection)

    def _show(self, host, fingerprint, answer):
        answer.append(QMessageBox.question(self.parent(), "New SSH host key",
                      "%s\n%s\n\nIs this your server?" % (host, fingerprint)) == QMessageBox.Yes)

    def __call__(self, host, fingerprint):
        answer = []
        self.ask.emit(host, fingerprint, answer)
        return bool(answer and answer[0])


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Oracle Upgrade Builder v%s" % __version__)
        self.resize(1220, 860)
        self.setMinimumSize(1040, 640)
        self.project = plan_mod.Project()
        self.steps = plan_mod.plan(self.project)
        self.status, self.history, self.errors = {}, {}, {}
        self.skip_files = set()
        self.thread, self.transport, self.running = None, None, None
        self.session = None
        APP_DIR.mkdir(parents=True, exist_ok=True)
        self.asker = HostKeyAsker(self)
        self.theme = ThemeController(QApplication.instance(), QSettings(APP, APP))
        self._build()
        self.theme.changed.connect(self._recolor)
        auto = APP_DIR / "project.json"
        if auto.exists():
            try:
                self.project = plan_mod.Project.load(auto)
                self.history = QSettings(APP, APP).value("history", {}) or {}
            except (OSError, ValueError):
                pass
        self.to_form()
        self._recolor(self.theme.mode)
        self.go(0)
        self.clock = QTimer(self)
        self.clock.timeout.connect(self._tick)
        self.clock.start(1000)

    # ------------------------------------------------------------ frame
    def _build(self):
        central = QWidget()
        central.setObjectName("central")
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        header = QFrame()
        header.setObjectName("header")
        h = QHBoxLayout(header)
        h.setContentsMargins(18, 10, 18, 10)
        names = QVBoxLayout()
        title = QLabel("Oracle Upgrade Builder v%s" % __version__)
        title.setObjectName("title")
        sub = QLabel("Oracle Database and Grid Infrastructure upgrades")
        sub.setObjectName("subtitle")
        names.addWidget(title)
        names.addWidget(sub)
        h.addLayout(names)
        h.addStretch()
        self.pw_ssh = self._secret("root SSH password")
        self.pw_sys = self._secret("SYS password")
        h.addWidget(self.pw_ssh)
        h.addWidget(self.pw_sys)
        theme = QComboBox()
        theme.addItems(["System", "Light", "Dark"])
        theme.setCurrentText(self.theme.preference.title())
        theme.currentTextChanged.connect(lambda v: self.theme.set_preference(v.lower()))
        h.addWidget(theme)
        outer.addWidget(header)

        body = QHBoxLayout()
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(190)
        rv = QVBoxLayout(rail)
        self.nav = []
        for i, (label, icon) in enumerate(NAV):
            b = QPushButton(label)
            b.setObjectName("nav")
            b.setCheckable(True)
            b.setProperty("icon_name", icon)
            b.clicked.connect(lambda _=False, n=i: self.go(n))
            rv.addWidget(b)
            self.nav.append(b)
        rv.addStretch()
        body.addWidget(rail)

        self.pages = QStackedWidget()
        for page in (self._page_welcome(), self._page_home(), self._page_server(), self._page_files(), self._page_method(), self._page_upgrade(),
                     self._page_logs(), self._page_components()):
            self.pages.addWidget(page)
        self.console = QPlainTextEdit()
        self.console.setObjectName("log")
        self.console.setReadOnly(True)
        self.console.setMaximumBlockCount(20000)
        self.hl_console = Highlight(self.console.document(), lambda: self.theme.mode)
        live = QWidget()
        lv = QVBoxLayout(live)
        lv.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        self.now = QLabel("Idle")
        self.now.setObjectName("card_title")
        bar.addWidget(self.now)
        bar.addStretch()
        self.find = QLineEdit()
        self.find.setPlaceholderText("Find in live log (Enter)")
        self.find.returnPressed.connect(self._find)
        bar.addWidget(self.find)
        bar.addWidget(button("Save log...", lambda: self._save_text(self.console, "oub_live.log")))
        bar.addWidget(button("Open log folder", self._open_folder))
        lv.addLayout(bar)
        lv.addWidget(self.console)
        split = QSplitter(Qt.Vertical)
        split.addWidget(self.pages)
        split.addWidget(live)
        split.setSizes([520, 280])
        body.addWidget(split, 1)
        outer.addLayout(body, 1)

    def _secret(self, hint):
        e = QLineEdit()
        e.setEchoMode(QLineEdit.Password)
        e.setPlaceholderText(hint + " (not saved)")
        e.setFixedWidth(200)
        return e

    def _page(self, heading):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(16, 12, 16, 8)
        t = QLabel(heading)
        t.setObjectName("home_title")
        v.addWidget(t)
        return w, v

    def _page_welcome(self):
        w, v = self._page("Welcome: what do you want to upgrade?")
        grid = QGridLayout()
        self.cards = {}
        for n, (key, title, icon, text, colour, ready) in enumerate((
                ("db19", "Database 12.2 to 19c", "database", "Standby test, primary and the standbys after it", "t1", True),
                ("db26", "Database 19c to 26ai", "database", "Upgrade a 19c database to 26ai", "t2", False),
                ("gi19", "Grid Infrastructure 12 to 19c", "server", "Upgrade Grid Infrastructure and ASM", "t3", False),
                ("gi26", "Grid Infrastructure 19c to 26ai", "server", "Upgrade Grid Infrastructure and ASM", "t4", False))):
            tile = Tile(title, text, icon, colour)
            if ready:
                tile.set_status("Start")
                tile.clicked.connect(lambda _=False: self.go(1))
            else:
                tile.set_status("Coming later")
                tile.setEnabled(False)
                tile.setCursor(Qt.ForbiddenCursor)
            self.cards[key] = tile
            grid.addWidget(tile, n // 2, n % 2)
        v.addLayout(grid)
        v.addStretch()
        return w

    def _page_home(self):
        w, v = self._page("Upgrade 12.2 to 19c, step by step")
        grid = QGridLayout()
        for n, (page, title, icon, text, colour) in enumerate((
                (2, "Server", "server", "Server address, homes and names", "t1"),
                (3, "Files", "files", "19c home, OPatch, RUs, autoupgrade.jar", "t2"),
                (4, "Method", "database", "Snapshot or fail over, AutoUpgrade or DBUA", "t4"),
                (5, "Upgrade", "build", "Run the steps and follow their logs", "t3"),
                (6, "Server logs", "monitor", "Alert, broker, AutoUpgrade, DBUA, opatch", "t6"),
                (7, "Components", "check", "Find database components, remove unused ones", "t5"))):
            tile = Tile(title, text, icon, colour)
            tile.clicked.connect(lambda _=False, p=page: self.go(p))
            grid.addWidget(tile, n // 3, n % 3)
        v.addLayout(grid)
        warn = QLabel("Not yet run against a real Oracle server. Read each script before running it, and use it only "
                      "on the standby. The return to 12.2 must be confirmed with Oracle Support first.")
        warn.setObjectName("warn_box")
        warn.setWordWrap(True)
        v.addWidget(warn)
        v.addStretch()
        return w

    def _page_components(self):
        w, v = self._page("Database components")
        hint = QLabel("Detect reads the components of every container and changes nothing. Only components that Oracle "
                      "can remove safely, and that no user object uses, can be ticked. Best done before the upgrade, "
                      "on the copy that is upgraded. Removal cannot be undone: have a backup or restore point.")
        hint.setWordWrap(True)
        v.addWidget(hint)
        self.comp_table = QTableWidget(0, 5)
        self.comp_table.setHorizontalHeaderLabels(["Component", "ID", "Status", "Used by users", "Can it be removed?"])
        self.comp_table.horizontalHeader().setStretchLastSection(True)
        self.comp_table.verticalHeader().setVisible(False)
        self.comp_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.comp_table.setWordWrap(True)
        v.addWidget(self.comp_table, 1)
        row = QHBoxLayout()
        row.addWidget(button("Detect components", self.detect_components, True))
        row.addWidget(button("Remove ticked...", self.remove_components))
        row.addStretch()
        v.addLayout(row)
        return w

    def show_components(self, rows):
        self.comp_table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            note = "Yes. " + r["note"] if r["removable"] else r["note"]
            cells = (r["name"], r["id"], ", ".join(r["status"]), "; ".join(r["used"]) or "-", note)
            for j, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                if j == 0 and r["removable"]:
                    item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                    item.setCheckState(Qt.Unchecked)
                self.comp_table.setItem(i, j, item)
        self.comp_table.resizeColumnsToContents()
        self.comp_table.resizeRowsToContents()

    def ticked_components(self):
        items = [(self.comp_table.item(i, 0), self.comp_table.item(i, 1)) for i in range(self.comp_table.rowCount())]
        return [ident.text() for first, ident in items
                if first.flags() & Qt.ItemIsUserCheckable and first.checkState() == Qt.Checked]

    def detect_components(self):
        if not self.apply():
            return
        script, found = comp_mod.detect_script(self.project), []

        def work(log):
            runner = self._runner(log)
            runner.run("c00_components", script)
            found.extend(comp_mod.parse(runner.server_log("c00_components")))
        self._start("Detect components", work, lambda _r: self.show_components(found))

    def remove_components(self):
        ids = self.ticked_components()
        if not ids:
            QMessageBox.information(self, "Components", "Press Detect components, then tick what to remove.")
            return
        if not self.apply():
            return
        text, ok = ask_text(
            self, "Remove components", "Remove %s from every container of this database.\n\nThis cannot be undone. "
            "You must have a backup or a restore point. An application that builds Oracle Text or Workspace Manager "
            "calls at run time is not detected: ask the application owners first.\n\nType the host name (%s) to "
            "run it:" % (", ".join(ids), self.project.hostname))
        if not ok or text.strip() != self.project.hostname:
            return
        script = comp_mod.remove_script(self.project, ids)

        def done(_r):
            self.show_components([])
            QMessageBox.information(self, "Components", "Removed. Press Detect components to check. If AutoUpgrade "
                                    "analyze was already run, run it again.")
        self._start("Remove components", lambda log: self._runner(log).run("c01_remove", script), done)

    def _page_server(self):
        w, v = self._page("Server")
        inner = QWidget()
        form = QFormLayout(inner)
        self.inputs = {}
        for key, label in FIELDS:
            self.inputs[key] = QLineEdit()
            form.addRow(label, self.inputs[key])
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        form.addRow("SSH port", self.port)
        self.auth = QComboBox()
        self.auth.addItems(["password", "key"])
        form.addRow("SSH authentication (user root)", self.auth)
        self.key_file = QLineEdit()
        form.addRow("Private key file", self.key_file)
        self.stop_ship = QCheckBox("Stop redo shipping to this standby during the test (broker LogShipping=OFF)")
        form.addRow("", self.stop_ship)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(inner)
        v.addWidget(area)
        row = QHBoxLayout()
        row.addWidget(button("Detect from server", self.detect, True))
        row.addWidget(button("Save and apply", self.apply))
        row.addWidget(button("Test connection", self.test_connection))
        row.addStretch()
        v.addLayout(row)
        return w

    def _page_files(self):
        w, v = self._page("Installer files on this computer")
        hint = QLabel("A file on this computer, or server:/full/path.zip for a file that is already on the server.")
        hint.setWordWrap(True)
        v.addWidget(hint)
        form = QFormLayout()
        self.files, ru_widgets = {}, []
        for key, label, _required in plan_mod.FILES:
            edit = QLineEdit()
            edit.setReadOnly(True)
            row = QHBoxLayout()
            row.addWidget(edit)
            browse = button("Browse...", lambda k=key: self._browse(k))
            row.addWidget(browse)
            if key == "combo_zip":
                row.addWidget(button("Clear", edit.clear))
            form.addRow(label, row)
            self.files[key] = edit
            if key in plan_mod.RU_FILES:
                ru_widgets += [edit, browse]
        self.files["combo_zip"].textChanged.connect(lambda text: [w.setEnabled(not text) for w in ru_widgets])
        v.addLayout(form)
        v.addStretch()
        return w

    def _page_upgrade(self):
        w, v = self._page("Upgrade")
        stats = QHBoxLayout()
        self.stats = {}
        for key, label, colour in (("done", "Done", "t3"), ("failed", "Failed", "t6"), ("elapsed", "This step", "t1"),
                                   ("total", "Time in all steps", "t2")):
            self.stats[key] = StatTile(label, colour)
            stats.addWidget(self.stats[key])
        self.stats["elapsed"].set_value("00:00:00")
        v.addLayout(stats)
        row = QHBoxLayout()
        self.busy_off = [button("Run selected step", self.run_selected, True),
                         button("Read progress", self.read_progress),
                         button("Show step log", self.show_step_log),
                         button("Mark as done", self.mark_done)]
        for b in self.busy_off:
            row.addWidget(b)
        self.btn_stop = button("Stop waiting", self.stop)
        self.btn_stop.setObjectName("danger")
        self.btn_stop.setEnabled(False)
        row.addWidget(self.btn_stop)
        v.addLayout(row)
        self.problem = QLabel()
        self.problem.setObjectName("warn_box")
        self.problem.setWordWrap(True)
        self.problem.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.problem.hide()
        v.addWidget(self.problem)
        split = QSplitter(Qt.Horizontal)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.currentRowChanged.connect(self._preview)
        right = QSplitter(Qt.Vertical)
        self.help = QPlainTextEdit()
        self.help.setReadOnly(True)
        self.script = QPlainTextEdit()
        self.script.setObjectName("code")
        self.script.setReadOnly(True)
        right.addWidget(self.help)
        right.addWidget(self.script)
        right.setSizes([90, 250])
        split.addWidget(self.list)
        split.addWidget(right)
        split.setSizes([430, 560])
        v.addWidget(split, 1)
        return w

    def _page_logs(self):
        w, v = self._page("Server logs")
        row = QHBoxLayout()
        b1 = button("List log files", self.list_logs, True)
        b2 = button("Open selected", self.open_log)
        self.errors_only = QCheckBox("Errors only")
        row.addWidget(b1)
        row.addWidget(b2)
        row.addWidget(self.errors_only)
        row.addStretch()
        row.addWidget(button("Save shown log...", lambda: self._save_text(self.viewer, "oub_server.log")))
        v.addLayout(row)
        self.log_buttons = [b1, b2]
        split = QSplitter(Qt.Horizontal)
        self.log_files = QListWidget()
        self.log_files.itemDoubleClicked.connect(lambda _i: self.open_log())
        self.viewer = QPlainTextEdit()
        self.viewer.setObjectName("log")
        self.viewer.setReadOnly(True)
        self.hl_viewer = Highlight(self.viewer.document(), lambda: self.theme.mode)
        split.addWidget(self.log_files)
        split.addWidget(self.viewer)
        split.setSizes([330, 660])
        v.addWidget(split, 1)
        return w

    def _page_method(self):
        w, v = self._page("Upgrade method and options")
        self.method = TileGroup("t1", "database", (("autoupgrade", "AutoUpgrade", "Oracle's preferred tool"),
                                                   ("dbua", "DBUA (silent)", "Upgrade Assistant without a screen")))
        v.addWidget(QLabel("What this server is:"))
        self.standby_mode = TileGroup("t2", "database", (("snapshot", "Snapshot standby", "Test, then return to 12.2"),
                                                         ("failover", "Fail over", "Independent database, no return"),
                                                         ("primary", "Primary", "Upgrade production"),
                                                         ("redo", "Standby after primary", "Follow by redo apply")))
        v.addWidget(self.standby_mode)
        self.fo_grp = QCheckBox("Restore point before the failover (uses FRA space)")
        v.addWidget(self.fo_grp)
        self.fo_broker = QCheckBox("If remove database fails: stop the broker on the primary before the sqlplus change")
        v.addWidget(self.fo_broker)
        v.addWidget(QLabel("Upgrade tool:"))
        v.addWidget(self.method)
        self.opts = {}
        for key, text in (("opt_grp", "Restore point made by the upgrade tool (GRP)"),
                          ("opt_timezone", "Upgrade the time zone file"),
                          ("opt_recompile", "Recompile invalid objects after the upgrade"),
                          ("opt_dict_stats", "Gather dictionary statistics before the upgrade (AutoUpgrade)"),
                          ("opt_drop_grp", "Drop the tool's restore point after success (AutoUpgrade)"),
                          ("opt_au_restart", "Upgrade again from the beginning, after a failed upgrade (AutoUpgrade)")):
            self.opts[key] = QCheckBox(text)
            v.addWidget(self.opts[key])
        self.grp_note = note = QLabel(GRP_NOTES["snapshot"])
        note.setObjectName("warn_box")
        note.setWordWrap(True)
        v.addWidget(note)
        self.au_extra_label = QLabel("Extra AutoUpgrade lines, one per line (upg1.name=value):")
        v.addWidget(self.au_extra_label)
        self.au_extra = QPlainTextEdit()
        self.au_extra.setMaximumHeight(70)
        v.addWidget(self.au_extra)
        self.method.currentIndexChanged.connect(lambda _i: self._method_changed())
        self.standby_mode.currentIndexChanged.connect(lambda _i: self._method_changed())
        v.addWidget(button("Save and apply", self.apply, True))
        v.addStretch()
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(w)
        return area

    def _method_changed(self):
        au = self.method.currentData() == "autoupgrade"
        mode = self.standby_mode.currentData()
        failover = mode == "failover"
        self.fo_grp.setVisible(failover)
        self.fo_broker.setVisible(failover)
        self.grp_note.setVisible(mode in ("snapshot", "primary"))
        self.grp_note.setText(GRP_NOTES.get(mode, GRP_NOTES["snapshot"]))
        self.stop_ship.setEnabled(mode == "snapshot")
        for x in (self.opts["opt_dict_stats"], self.opts["opt_drop_grp"], self.opts["opt_au_restart"], self.au_extra_label, self.au_extra):
            x.setVisible(au)

    def go(self, page):
        self.pages.setCurrentIndex(page)
        for i, b in enumerate(self.nav):
            b.setChecked(i == page)

    def _recolor(self, mode):
        recolor(self, mode)
        for b in self.nav:
            b.setIcon(icons.icon(b.property("icon_name"), COLORS[mode]["rail_text"]) if hasattr(icons, "icon") else b.icon())
        self.hl_console.rehighlight()
        self.hl_viewer.rehighlight()
        self._fill()

    # ------------------------------------------------------------ project
    def to_form(self):
        p = self.project
        for key, edit in self.inputs.items():
            edit.setText(getattr(p, key))
        self.port.setValue(p.ssh_port)
        self.auth.setCurrentText(p.auth)
        self.key_file.setText(p.key_file)
        self.stop_ship.setChecked(p.stop_shipping)
        self.method.setCurrentIndex(max(self.method.findData(p.method), 0))
        self.standby_mode.setCurrentIndex(max(self.standby_mode.findData(p.standby_mode), 0))
        self.fo_grp.setChecked(p.opt_failover_grp)
        self.fo_broker.setChecked(p.opt_stop_pri_broker)
        for key, box in self.opts.items():
            box.setChecked(getattr(p, key))
        self.au_extra.setPlainText(p.au_extra)
        self._method_changed()
        for key, edit in self.files.items():
            edit.setText(p.files.get(key, ""))
        self.steps = plan_mod.plan(p)
        self._fill()

    def apply(self, quiet=False) -> bool:
        p = plan_mod.Project(**{k: e.text().strip() for k, e in self.inputs.items()})
        p.ssh_port, p.auth, p.key_file = self.port.value(), self.auth.currentText(), self.key_file.text().strip()
        p.stop_shipping = self.stop_ship.isChecked()
        p.method = self.method.currentData()
        p.standby_mode = self.standby_mode.currentData()
        p.opt_failover_grp = self.fo_grp.isChecked()
        p.opt_stop_pri_broker = self.fo_broker.isChecked()
        for key, box in self.opts.items():
            setattr(p, key, box.isChecked())
        p.au_extra = self.au_extra.toPlainText().strip()
        p.files = {k: e.text() for k, e in self.files.items() if e.text()}
        # the scripts compare with "hostname -s", so a domain typed here is dropped
        p.hostname, p.primary_hostname = p.hostname.split(".")[0], p.primary_hostname.split(".")[0]
        for key in ("hostname", "primary_hostname"):
            self.inputs[key].setText(getattr(p, key))
        problems = p.problems()
        if problems:
            if not quiet:
                QMessageBox.warning(self, "Check the settings", "\n".join(problems))
            return False
        if (p.name, p.address) != (self.project.name, self.project.address):
            self.status, self.history, self.errors = {}, {}, {}
            self.skip_files = set()
        self.project = p
        p.save(APP_DIR / "project.json")
        self.steps = plan_mod.plan(p)
        self._fill()
        return True

    def _browse(self, key):
        path, _ = QFileDialog.getOpenFileName(self, "Choose file", "", "Installer files (*.zip *.jar);;All files (*)")
        if path:
            self.files[key].setText(path)

    # ------------------------------------------------------------ steps
    def _fill(self):
        row = self.list.currentRow()
        self.list.blockSignals(True)
        self.list.clear()
        c = COLORS[self.theme.mode]
        phase = ""
        for n, s in enumerate(self.steps, 1):
            state = self.status.get(s.id, "")
            h = self.history.get(s.id)
            when = "\n      %s, took %s" % (h["start"], h["took"]) if h else ""
            head = "%s\n" % s.phase.upper() if s.phase != phase else ""
            phase = s.phase
            item = QListWidgetItem("%s%s  %02d  %s%s" % (head, MARK.get(state, "○"), n, s.title, when))
            if state:
                item.setForeground(QBrush(QColor(c[{"done": "ok", "failed": "fail", "running": "warn"}[state]])))
            self.list.addItem(item)
        self.list.blockSignals(False)
        self.list.setCurrentRow(max(row, 0))
        self._preview(self.list.currentRow())
        self.stats["done"].set_value("%d / %d" % (sum(v == "done" for v in self.status.values()), len(self.steps)))
        self.stats["failed"].set_value(sum(v == "failed" for v in self.status.values()))
        self.stats["total"].set_value(span(sum(h.get("seconds", 0) for h in self.history.values())))

    def _preview(self, row):
        if not 0 <= row < len(self.steps):
            return
        s = self.steps[row]
        self.help.setPlainText(s.help)
        self.script.setPlainText(s.script or "(no script: %s step)" % s.kind)
        error = self.errors.get(s.id, "")
        self.problem.setText("Step failed: %s\n\nWhat to check: %s" % (error, s.help) if error else "")
        self.problem.setVisible(bool(error))

    def _current(self):
        row = self.list.currentRow()
        return self.steps[row] if 0 <= row < len(self.steps) else None

    def _host(self):
        p = self.project
        return HostCfg(p.address, p.ssh_port, p.auth, p.key_file, "standby")

    def _connect(self, host=None):
        if self.transport:
            self.transport.close()
        h = host or self._host()
        self.transport = SshTransport({SshTransport.host_key(h): self.pw_ssh.text()},
                                      str(APP_DIR / "known_hosts"), self.asker)

    def _runner(self, log):
        return Runner(self.transport, self._host(), self.project.name, log, sys_password=self.pw_sys.text())

    def detect(self, sid=""):
        """Fill the Server page from the server itself.  Needs only the address and the root login."""
        sid = sid if isinstance(sid, str) else ""
        address = self.inputs["address"].text().strip()
        if not address:
            QMessageBox.warning(self, "Detect", "Enter the server address first.")
            return
        h = HostCfg(address, self.port.value(), self.auth.currentText(), self.key_file.text().strip(), "standby")

        def work(log):
            r = self.transport.run(h, detect_mod.script(sid), timeout=180)
            log(r.out)
            if r.rc != 0:
                raise RuntimeError("detection failed (exit %d)" % r.rc)
            return r.out
        self._start("Detect from server", work, lambda out: self._detected(out), host=h)

    def _detected(self, out):
        values, notes, sids, role, dests = detect_mod.parse(out)
        if sids:
            choice, ok = QInputDialog.getItem(self, "Detect", "More than one database on this server:", sids, 0, False)
            if ok:
                self.detect(choice)
            return
        for key in detect_mod.KEYS:
            self.inputs[key].setText(values.get(key, ""))
        # the project name is the state folder on the server: a name that exists is never changed
        if not self.inputs["name"].text().strip():
            self.inputs["name"].setText(values.get("db_unique_name", values.get("sid", "")))
        if role == "PRIMARY" and dests:
            self.standby_mode.setCurrentIndex(self.standby_mode.findData("primary"))
            notes.insert(0, "Primary with %d standby destination(s): 'primary' was selected on the Method page." % dests)
        elif role:
            notes.insert(0, "Database role: %s. Check the choice on the Method page." % role)
        missing = [label for key, label in FIELDS if key in detect_mod.KEYS and key not in values]
        if missing:
            notes.append("Still empty: " + ", ".join(missing))
        QMessageBox.information(self, "Detect", "\n\n".join(notes + ["Check the fields, then press Save and apply."]))

    def test_connection(self):
        if not self.apply():
            return

        def work(log):
            r = self.transport.run(self._host(), "hostname; cat /etc/oracle-release; date; ps -eo args | grep '^ora_pmon' || true\n",
                                   timeout=60)
            log(r.out)
        self._start("Test connection", work)

    def run_selected(self):
        s = self._current()
        if not s or not self.apply():
            return
        s = self._current()
        index = self.steps.index(s)
        earlier = [x for x in self.steps[:index] if self.status.get(x.id) != "done" and not x.repeatable]
        if earlier and not s.repeatable:
            QMessageBox.warning(self, "Order", "Finish this step first (or use Read progress):\n\n%s" % earlier[0].title)
            return
        if s.kind == "manual":
            if QMessageBox.question(self, s.title, s.help + "\n\nIs all of this done?") == QMessageBox.Yes:
                self._manual_done(s)
            return
        if s.kind == "upload":
            missing = [label for key, label, required in plan_mod.needed_files(self.project)
                       if required and key not in self.skip_files and not file_ok(self.project.files.get(key, ""))]
            if missing:
                QMessageBox.warning(self, "Files", "Choose these on the Files page:\n\n" + "\n".join(missing))
                return
            wrong = [w for w in plan_mod.wrong_files(self.project.files) if w.split(":")[0] not in self.skip_files]
            if wrong:
                QMessageBox.warning(self, "Files", "\n".join(wrong))
                return
        if s.confirm:
            text, ok = ask_text(self, "Confirm: " + s.title,
                                            "%s\n\nType the host name of this server (%s) to run it:" % (s.confirm, self.project.hostname))
            if not ok or text.strip() != self.project.hostname:
                return
        if s.needs_password and not self.pw_sys.text():
            QMessageBox.warning(self, "Password", "Enter the SYS password at the top.")
            return
        self._run_step(s)

    def _run_step(self, s):
        self.status[s.id] = "running"
        self.errors.pop(s.id, None)
        started = time.time()
        self.session = APP_DIR / "logs" / ("oub_%s_%s.log" % (s.id, datetime.now().strftime("%Y%m%d_%H%M%S")))
        self.session.parent.mkdir(exist_ok=True)

        found = []

        def work(log):
            runner = self._runner(log)
            if s.kind == "upload":
                self._upload(log)
                runner.mark_done(s.id)
            else:
                runner.run(s.id, s.script, s.needs_password)
                if s.id == "s00_detect":
                    text = runner.server_log(s.id)
                    found.extend(re.findall(r"^OUB-(DONE|NOFILE) (\w+)", text, re.M))
                    for kind, what in found:
                        if kind == "DONE":
                            runner.mark_done(what)

        def finish(state, error=""):
            seconds = time.time() - started
            if s.id == "s00_detect" and state == "done":
                self.skip_files = {what for kind, what in found if kind == "NOFILE"}
                for kind, what in found:
                    if kind == "DONE":
                        self.status[what] = "done"
                        self.errors.pop(what, None)
                        self._log("already done: " + what)
            self.status[s.id] = state
            if error:
                self.errors[s.id] = error
            self.history[s.id] = {"start": datetime.fromtimestamp(started).strftime("%Y-%m-%d %H:%M"),
                                  "took": span(seconds), "seconds": seconds}
            QSettings(APP, APP).setValue("history", self.history)
            self._log("=== %s: %s after %s" % ("finished" if state == "done" else "FAILED", s.title, span(seconds)))
            self.session = None
            self.stats["elapsed"].set_value(span(seconds))
            self._fill()
            QApplication.alert(self)

        self.running = (s, started)
        self._fill()
        self._start(s.title, work, lambda _r: finish("done"), lambda e: finish("failed", e))

    def _upload(self, log):
        h, p = self._host(), self.project
        for key, _label, _required in plan_mod.needed_files(p):
            if key in self.skip_files:
                log("%s: not needed, already on the server" % key)
                continue
            local = p.files[key]
            folder = "%s/%s" % (p.stage_dir, key)
            guard = 'H=$(hostname -s); [ "${H,,}" = %s ] || { echo "wrong host $H"; exit 1; }\n' % p.hostname.lower()
            if local.startswith("server:"):
                src = local[len("server:"):]
                r = self.transport.run(h, guard + "[ -f %s ] || { echo 'no such file on the server'; exit 1; }\n"
                                       "mkdir -p %s && find %s -maxdepth 1 \\( -type f -o -type l \\) -delete && ln -s %s %s/\n"
                                       % (src, folder, folder, src, folder), timeout=60)
                if r.rc != 0:
                    raise RuntimeError("cannot use %s: %s" % (src, r.out))
                log("using the file on the server: %s" % src)
                continue
            r = self.transport.run(h, guard + "mkdir -p %s && chmod 755 %s %s && rm -f %s/*.zip.old\n"
                                   "find %s -maxdepth 1 \\( -type f -o -type l \\) ! -name '%s*' -delete\n"
                                   % (folder, folder, p.stage_dir, folder, folder, os.path.basename(local)), timeout=60)
            if r.rc != 0:
                raise RuntimeError("cannot prepare %s: %s" % (folder, r.out))
            self.transport.upload(h, local, "%s/%s" % (folder, os.path.basename(local)), log)

    def _manual_done(self, s):
        def work(log):
            self._runner(log).mark_done(s.id)

        def ok(_):
            self.status[s.id] = "done"
            self.errors.pop(s.id, None)
            self._fill()
        self._start(s.title, work, ok)

    def mark_done(self):
        s = self._current()
        if not s or not self.apply():
            return
        s = self._current()
        text, ok = ask_text(self, "Mark as done", "Only if you finished this step yourself and checked it.\n"
                                        "Type DONE:")
        if ok and text.strip() == "DONE":
            self._manual_done(s)

    def read_progress(self):
        if not self.apply():
            return

        def ok(found):
            self.status = found
            self._fill()
        self._start("Read progress", lambda log: self._runner(log).states([s.id for s in self.steps]), ok)

    def show_step_log(self):
        s = self._current()
        if not s or not self.apply():
            return
        s = self._current()

        def ok(text):
            self.viewer.setPlainText(text or "(no log on the server for this step yet)")
            self.go(6)
        self._start("Step log", lambda log: self._runner(log).server_log(s.id), ok)

    def stop(self):
        if self.transport:
            self.transport.cancel()

    # ------------------------------------------------------------ server logs
    def list_logs(self):
        if not self.apply():
            return
        script = plan_mod.log_list_script(self.project)

        def ok(out):
            self.log_files.clear()
            self.log_files.addItems([x for x in out.splitlines() if x.startswith("/")])
        self._start("List log files", lambda log: self.transport.run(self._host(), script, timeout=180).out, ok)

    def open_log(self):
        item = self.log_files.currentItem()
        if not item:
            return
        script = plan_mod.log_read_script(item.text(), self.errors_only.isChecked())

        def ok(out):
            self.viewer.setPlainText(out or "(nothing to show)")
            self.viewer.verticalScrollBar().setValue(self.viewer.verticalScrollBar().maximum())
        self._start("Read log", lambda log: self.transport.run(self._host(), script, timeout=120).out, ok)

    # ------------------------------------------------------------ worker
    def _start(self, name, work, on_ok=None, on_error=None, host=None):
        if self.thread is not None:
            QMessageBox.information(self, "Busy", "Wait for the current operation, or press Stop waiting.")
            return
        try:
            self._connect(host)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "SSH", str(exc))
            return
        self.now.setText("Running: " + name)
        self._log("=== %s  [%s]" % (name, datetime.now().strftime("%H:%M:%S")))
        thread, worker = QThread(self), Worker(work)
        worker.moveToThread(thread)
        self._callbacks = (on_ok, on_error)
        thread.started.connect(worker.run)
        worker.line.connect(self._log)
        worker.finished.connect(self._finished)
        self.thread, self.worker = thread, worker
        for b in self.busy_off + self.log_buttons:
            b.setEnabled(False)
        self.btn_stop.setEnabled(True)
        thread.start()

    def _finished(self, result, error):
        self.thread.quit()
        self.thread.wait()
        self.thread = None
        on_ok, on_error = self._callbacks
        for b in self.busy_off + self.log_buttons:
            b.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.now.setText("Idle")
        self.running = None
        if error:
            self._log("ERROR: " + error)
            if on_error:
                on_error(error)
            else:
                QMessageBox.warning(self, "Failed", error)
        elif on_ok:
            on_ok(result)

    def _tick(self):
        if self.running:
            s, started = self.running
            took = span(time.time() - started)
            self.stats["elapsed"].set_value(took)
            self.now.setText("Running: %s   %s" % (s.title, took))

    def _log(self, line):
        self.console.appendPlainText(line)
        if self.session:
            with open(self.session, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def _find(self):
        if not self.console.find(self.find.text()):
            self.console.moveCursor(self.console.textCursor().MoveOperation.Start)
            self.console.find(self.find.text())

    def _save_text(self, box, name):
        path, _ = QFileDialog.getSaveFileName(self, "Save log", name)
        if path:
            Path(path).write_text(box.toPlainText(), encoding="utf-8")

    def _open_folder(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        (APP_DIR / "logs").mkdir(exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(APP_DIR / "logs")))

    def closeEvent(self, event):  # noqa: N802
        if self.thread is not None:
            QMessageBox.information(self, "Busy", "Press Stop waiting first. The step keeps running on the server.")
            event.ignore()
            return
        if self.transport:
            self.transport.close()
        event.accept()


def self_check(out: str) -> int:
    """Build the window and every step once, without a server. Used to test the built exe."""
    try:
        import paramiko  # noqa: F401
        win = MainWindow()
        steps = plan_mod.plan(plan_mod.Project(address="x", ntp_server="ntp"))
        assert steps[0].id == "s00_detect" and len({s.id for s in steps}) == len(steps)
        fail_over = plan_mod.plan(plan_mod.Project(address="x", ntp_server="ntp", standby_mode="failover"))
        assert {"s12_timezone", "z80_compatible", "s13_multimedia", "z70_jobs_back", "z90_remove_home"} <= {s.id for s in fail_over}
        assert win.windowTitle().endswith(__version__)
        text, rc = "OK %s, %d steps" % (__version__, len(steps)), 0
    except Exception:  # noqa: BLE001
        text, rc = traceback.format_exc(), 1
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(text, encoding="utf-8")
    return rc


def main() -> int:
    app = QApplication(sys.argv)
    f = QFont()
    f.setFamilies(["Segoe UI", "DejaVu Sans"])
    app.setFont(f)
    if len(sys.argv) == 3 and sys.argv[1] == "--self-check":
        return self_check(sys.argv[2])
    win = MainWindow()
    win.show()
    return app.exec()
