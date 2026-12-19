import csv
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from collections import defaultdict
from datetime import datetime

from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtGui import QKeySequence, QPixmap
from PyQt5.QtWidgets import (
    QAction,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

try:
    from send2trash import send2trash
    HAS_SEND2TRASH = True
except ImportError:
    HAS_SEND2TRASH = False

APP_NAME = "Smart File Manager"
APP_VERSION = "1.2.0"
CHUNK_SIZE = 65536
LOG_DIR_NAME = ".smart_organizer_logs"
CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".smart_file_manager_config.json")
DEFAULT_SKIP_EXTS = {".tmp", ".temp", ".crdownload", ".part", ".ds_store"}

CATEGORIES = {
    "Images": [".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg"],
    "Videos": [".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv"],
    "Audio": [".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a"],
    "Documents/PDFs": [".pdf"],
    "Documents/Word_Text": [".doc", ".docx", ".txt", ".rtf", ".odt"],
    "Documents/Spreadsheets": [".xls", ".xlsx", ".csv"],
    "Documents/Presentations": [".ppt", ".pptx"],
    "Archives": [".zip", ".rar", ".7z", ".tar", ".gz"],
    "Code": [".py", ".cpp", ".c", ".h", ".java", ".js", ".html", ".css", ".json"],
    "Executables": [".exe", ".msi", ".apk", ".dmg", ".sh"],
}

FEATURE_GUIDE_HTML = """
<h2>Smart File Manager — Feature Guide</h2>
<p><b>Where do deleted files go?</b> Both single and batch deletions use <code>send2trash</code>, sending files to your OS <b>Recycle Bin</b> (Windows) or <b>Trash</b> (macOS/Linux) so you can restore them.</p>
<hr>
<h3>Duplicate Finder Tab</h3>
<ul>
  <li><b>3-Stage Scan (Start / Stop):</b> Groups files by size, checks a 4 KB partial SHA-256 hash, then verifies full SHA-256 hashes in a background thread so the UI never freezes.</li>
  <li><b>Recoverable Space Banner:</b> Live counter showing total bytes you can reclaim and how many duplicate groups remain.</li>
  <li><b>Skip Hidden &amp; Skip Exts:</b> Excludes dot-files/folders and temporary extensions (such as <code>.tmp</code>, <code>.part</code>) from scans.</li>
  <li><b>Search / Filter Box:</b> Filters displayed duplicate paths/filenames without re-scanning.</li>
  <li><b>Auto-Select Rule &amp; Batch Delete:</b> Checks duplicates using <i>Keep Oldest</i> or <i>Keep Newest</i> (by modification time) while leaving one copy unchecked, then moves checked items to Recycle Bin.</li>
  <li><b>Preview, Hash &amp; Clipboard:</b> Shows inline previews for images and text/code files, displays SHA-256, and lets you copy path/hash or open externally.</li>
  <li><b>Export Scan Report:</b> Saves duplicate groups to <code>.csv</code> or <code>.json</code>.</li>
</ul>
<h3>Smart Organizer Tab</h3>
<ul>
  <li><b>Preview Organization (Dry Run):</b> Shows planned category moves without touching files.</li>
  <li><b>Organize Files Now:</b> Moves loose root files into nested folders (<code>Images</code>, <code>Documents/PDFs</code>, <code>Code</code>, etc.), renames collisions safely, and writes a JSON log in <code>.smart_organizer_logs/</code>.</li>
  <li><b>Undo Last Organize:</b> Reverts the most recent organize run using its JSON log.</li>
  <li><b>Clean Empty Subfolders:</b> Removes empty subfolders (ignoring <code>.smart_organizer_logs</code>).</li>
  <li><b>Export Move Log:</b> Exports the last organizer run/preview as <code>.csv</code> or <code>.json</code>.</li>
</ul>
"""


def format_size(size_bytes):
    size_bytes = max(0, float(size_bytes))
    for unit in ["B", "KB", "MB", "GB"]:
        if size_bytes < 1024:
            return f"{size_bytes:.2f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.2f} TB"


def open_file_externally(path):
    if platform.system() == "Windows":
        os.startfile(path)
    elif platform.system() == "Darwin":
        subprocess.call(("open", path))
    else:
        subprocess.call(("xdg-open", path))


def is_protected_path(path):
    norm = os.path.abspath(path).lower()
    protected = {
        "/",
        "c:\\",
        "c:\\windows",
        "c:\\program files",
        "c:\\program files (x86)",
        "/system",
        "/usr",
        "/bin",
        "/etc",
    }
    return norm in protected


def load_config():
    defaults = {
        "last_dir": "",
        "skip_hidden": True,
        "skip_exts": sorted(DEFAULT_SKIP_EXTS),
        "rule_index": 0,
    }
    try:
        if os.path.exists(CONFIG_PATH):
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    defaults.update(data)
    except (OSError, json.JSONDecodeError):
        pass
    return defaults


def save_config(data):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except OSError:
        pass


def get_hash(filepath, first_chunk_only=False):
    hasher = hashlib.sha256()
    try:
        with open(filepath, "rb") as f:
            if first_chunk_only:
                hasher.update(f.read(4096))
            else:
                while chunk := f.read(CHUNK_SIZE):
                    hasher.update(chunk)
        return hasher.hexdigest()
    except (OSError, PermissionError):
        return None


class DuplicateScannerThread(QThread):
    progress = pyqtSignal(str, int)
    finished_scan = pyqtSignal(dict)

    def __init__(self, target_dir, skip_hidden=True, skip_exts=None):
        super().__init__()
        self.target_dir = target_dir
        self.skip_hidden = skip_hidden
        self.skip_exts = {e.lower() for e in (skip_exts or set())}
        self._is_running = True

    def stop(self):
        self._is_running = False

    def run(self):
        self.progress.emit("Stage 1/3: Grouping files by size...", 10)
        size_map = defaultdict(list)

        for root, dirs, files in os.walk(self.target_dir):
            dirs[:] = [
                d for d in dirs
                if d != LOG_DIR_NAME and not (self.skip_hidden and d.startswith("."))
            ]
            if not self._is_running:
                self.finished_scan.emit({})
                return
            for name in files:
                if self.skip_hidden and name.startswith("."):
                    continue
                ext = os.path.splitext(name)[1].lower()
                if ext in self.skip_exts:
                    continue
                path = os.path.join(root, name)
                try:
                    if not os.path.islink(path):
                        size = os.path.getsize(path)
                        if size > 0:
                            size_map[size].append(path)
                except OSError:
                    continue

        potential_dups = {s: p for s, p in size_map.items() if len(p) > 1}

        self.progress.emit("Stage 2/3: Checking partial hashes...", 40)
        partial_map = defaultdict(list)
        total_s = max(1, len(potential_dups))
        for idx, (size, paths) in enumerate(potential_dups.items()):
            if not self._is_running:
                self.finished_scan.emit({})
                return
            for path in paths:
                p_hash = get_hash(path, first_chunk_only=True)
                if p_hash:
                    partial_map[(size, p_hash)].append(path)
            if idx % 25 == 0:
                self.progress.emit("Stage 2/3: Checking partial hashes...", 40 + int(30 * idx / total_s))

        potential_dups_2 = {k: p for k, p in partial_map.items() if len(p) > 1}

        self.progress.emit("Stage 3/3: Verifying full SHA-256 hashes...", 72)
        full_map = defaultdict(list)
        total_p = max(1, len(potential_dups_2))
        for idx, (_, paths) in enumerate(potential_dups_2.items()):
            if not self._is_running:
                self.finished_scan.emit({})
                return
            for path in paths:
                f_hash = get_hash(path, first_chunk_only=False)
                if f_hash:
                    full_map[f_hash].append(path)
            if idx % 10 == 0:
                self.progress.emit("Stage 3/3: Verifying full SHA-256 hashes...", 72 + int(25 * idx / total_p))

        duplicates = {h: p for h, p in full_map.items() if len(p) > 1}
        self.progress.emit(f"Done! Found {len(duplicates)} duplicate groups.", 100)
        self.finished_scan.emit(duplicates)


def get_category(ext):
    ext = ext.lower()
    for category, extensions in CATEGORIES.items():
        if ext in extensions:
            return category
    return "Others"


def _get_log_dir(target_dir):
    return os.path.join(target_dir, LOG_DIR_NAME)


def save_organize_log(target_dir, actions):
    log_dir = _get_log_dir(target_dir)
    os.makedirs(log_dir, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = os.path.join(log_dir, f"organize_{timestamp}.json")
    payload = {
        "created_at": datetime.now().isoformat(),
        "target_dir": target_dir,
        "moves": [{"src": src, "dst": dst, "category": cat} for src, dst, cat in actions],
    }
    with open(log_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    return log_path


def get_latest_log_path(target_dir):
    log_dir = _get_log_dir(target_dir)
    if not os.path.isdir(log_dir):
        return None
    logs = sorted(
        f for f in os.listdir(log_dir) if f.startswith("organize_") and f.endswith(".json")
    )
    return os.path.join(log_dir, logs[-1]) if logs else None


def organize_folder(target_dir, dry_run=False):
    actions = []
    for item in os.listdir(target_dir):
        if item == LOG_DIR_NAME or item.startswith("."):
            continue
        item_path = os.path.join(target_dir, item)
        if os.path.isfile(item_path):
            _, ext = os.path.splitext(item)
            category = get_category(ext)
            dest_dir = os.path.join(target_dir, category)
            dest_path = os.path.join(dest_dir, item)

            if os.path.exists(dest_path):
                base, extension = os.path.splitext(item)
                counter = 1
                while os.path.exists(dest_path):
                    dest_path = os.path.join(dest_dir, f"{base}_{counter}{extension}")
                    counter += 1

            actions.append((item_path, dest_path, category))
            if not dry_run:
                os.makedirs(dest_dir, exist_ok=True)
                shutil.move(item_path, dest_path)

    log_path = save_organize_log(target_dir, actions) if (not dry_run and actions) else None
    return actions, log_path


def undo_last_organize(target_dir):
    log_path = get_latest_log_path(target_dir)
    if not log_path:
        return [], None, "No undo log found for this folder."

    with open(log_path, "r", encoding="utf-8") as f:
        payload = json.load(f)

    reverted, errors = [], []
    for move in reversed(payload.get("moves", [])):
        src, dst = move["src"], move["dst"]
        if not os.path.exists(dst):
            errors.append(f"Missing moved file: {dst}")
            continue

        restore_path = src
        if os.path.exists(restore_path):
            base, ext = os.path.splitext(src)
            counter = 1
            while os.path.exists(restore_path):
                restore_path = f"{base}_restored_{counter}{ext}"
                counter += 1

        try:
            os.makedirs(os.path.dirname(restore_path), exist_ok=True)
            shutil.move(dst, restore_path)
            reverted.append((dst, restore_path))
        except OSError as exc:
            errors.append(f"Failed to restore {dst}: {exc}")

    if not errors:
        try:
            os.remove(log_path)
        except OSError:
            pass

    status = "; ".join(errors) if errors else f"Reverted {len(reverted)} files."
    return reverted, log_path, status


def find_empty_folders(target_dir):
    empty_dirs = []
    for root, _, _ in os.walk(target_dir, topdown=False):
        if os.path.abspath(root) == os.path.abspath(target_dir):
            continue
        if os.path.basename(root) == LOG_DIR_NAME:
            continue
        try:
            entries = [e for e in os.listdir(root) if e != LOG_DIR_NAME]
            if not entries:
                empty_dirs.append(root)
        except OSError:
            continue
    return empty_dirs


class HelpDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"{APP_NAME} — Help & Documentation")
        self.resize(700, 520)
        layout = QVBoxLayout(self)
        browser = QTextBrowser()
        browser.setHtml(FEATURE_GUIDE_HTML)
        layout.addWidget(browser)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        layout.addWidget(btn_close, alignment=Qt.AlignRight)


class SmartFileManager(QMainWindow):
    def __init__(self):
        super().__init__()
        self.config = load_config()
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.resize(1260, 790)
        self.selected_dir = ""
        self.scanner_thread = None
        self.scan_cancelled = False
        self.last_duplicates = {}
        self.last_org_actions = []

        self.init_menu_bar()
        self.init_ui()
        self.apply_saved_config()

        if not HAS_SEND2TRASH:
            QMessageBox.warning(
                self,
                "send2trash Not Installed",
                "Install 'send2trash' for Recycle Bin support:\npython -m pip install send2trash\n\n"
                "Deletion buttons are disabled until send2trash is installed.",
            )

    def init_menu_bar(self):
        menubar = self.menuBar()

        file_menu = menubar.addMenu("&File")
        act_open = QAction("&Select Folder...", self)
        act_open.setShortcut(QKeySequence("Ctrl+O"))
        act_open.triggered.connect(self.select_folder)
        file_menu.addAction(act_open)

        act_export_dup = QAction("Export Duplicate Report...", self)
        act_export_dup.triggered.connect(self.export_duplicate_report)
        file_menu.addAction(act_export_dup)

        act_export_org = QAction("Export Organize Log...", self)
        act_export_org.triggered.connect(self.export_organize_report)
        file_menu.addAction(act_export_org)

        file_menu.addSeparator()
        act_exit = QAction("E&xit", self)
        act_exit.setShortcut(QKeySequence("Ctrl+Q"))
        act_exit.triggered.connect(self.close)
        file_menu.addAction(act_exit)

        edit_menu = menubar.addMenu("&Edit")
        act_filter = QAction("&Focus Filter", self)
        act_filter.setShortcut(QKeySequence("Ctrl+F"))
        act_filter.triggered.connect(lambda: (self.tabs.setCurrentIndex(0), self.search_input.setFocus()))
        edit_menu.addAction(act_filter)

        act_clear = QAction("&Clear Checkboxes", self)
        act_clear.triggered.connect(self.clear_checks)
        edit_menu.addAction(act_clear)

        tools_menu = menubar.addMenu("&Tools")
        act_scan = QAction("&Start Duplicate Scan", self)
        act_scan.setShortcut(QKeySequence("F5"))
        act_scan.triggered.connect(self.start_scan)
        tools_menu.addAction(act_scan)

        act_undo = QAction("&Undo Last Organize", self)
        act_undo.triggered.connect(self.run_undo_organize)
        tools_menu.addAction(act_undo)

        act_clean = QAction("Clean &Empty Subfolders", self)
        act_clean.triggered.connect(self.clean_empty_subfolders)
        tools_menu.addAction(act_clean)

        help_menu = menubar.addMenu("&Help")
        act_guide = QAction("&Feature Guide", self)
        act_guide.setShortcut(QKeySequence("F1"))
        act_guide.triggered.connect(self.show_help_dialog)
        help_menu.addAction(act_guide)

        act_about = QAction("&About", self)
        act_about.triggered.connect(self.show_about_dialog)
        help_menu.addAction(act_about)

    def init_ui(self):
        main_widget = QWidget()
        self.setCentralWidget(main_widget)
        layout = QVBoxLayout(main_widget)

        top_layout = QHBoxLayout()
        self.dir_label = QLabel("No folder selected")
        self.dir_label.setStyleSheet("font-weight: bold; padding: 5px;")
        btn_browse = QPushButton("Select Folder")
        btn_browse.clicked.connect(self.select_folder)
        btn_help = QPushButton("Help (F1)")
        btn_help.clicked.connect(self.show_help_dialog)
        top_layout.addWidget(self.dir_label, 1)
        top_layout.addWidget(btn_browse)
        top_layout.addWidget(btn_help)
        layout.addLayout(top_layout)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        layout.addWidget(self.progress_bar)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)

        self.dup_tab = QWidget()
        self.setup_dup_tab()
        self.tabs.addTab(self.dup_tab, "Duplicate Finder")

        self.org_tab = QWidget()
        self.setup_org_tab()
        self.tabs.addTab(self.org_tab, "Smart Organizer")

        self.guide_tab = QWidget()
        self.setup_guide_tab()
        self.tabs.addTab(self.guide_tab, "Feature Guide")

        self.statusBar().showMessage("Ready")

    def apply_saved_config(self):
        self.chk_skip_hidden.setChecked(bool(self.config.get("skip_hidden", True)))
        exts = self.config.get("skip_exts", sorted(DEFAULT_SKIP_EXTS))
        self.skip_ext_input.setText(", ".join(exts))
        rule_idx = int(self.config.get("rule_index", 0))
        if 0 <= rule_idx < self.rule_combo.count():
            self.rule_combo.setCurrentIndex(rule_idx)
        last_dir = self.config.get("last_dir", "")
        if last_dir and os.path.isdir(last_dir):
            self.set_selected_folder(last_dir)

    def persist_current_config(self):
        self.config["last_dir"] = self.selected_dir
        self.config["skip_hidden"] = self.chk_skip_hidden.isChecked()
        self.config["skip_exts"] = sorted(self.parse_skip_exts())
        self.config["rule_index"] = self.rule_combo.currentIndex()
        save_config(self.config)

    def setup_dup_tab(self):
        layout = QVBoxLayout(self.dup_tab)

        self.wasted_label = QLabel("Recoverable Space: 0.00 B  |  Duplicate Groups: 0  |  Checked: 0")
        self.wasted_label.setStyleSheet(
            "background-color: #f4f6f9; border: 1px solid #d0d7de; "
            "border-radius: 6px; padding: 8px 12px; font-weight: bold; font-size: 13px;"
        )
        layout.addWidget(self.wasted_label)

        filter_layout = QHBoxLayout()
        self.chk_skip_hidden = QCheckBox("Skip hidden/dot files")
        self.chk_skip_hidden.setChecked(True)
        self.skip_ext_input = QLineEdit(", ".join(sorted(DEFAULT_SKIP_EXTS)))
        self.skip_ext_input.setPlaceholderText("Skip extensions e.g. .tmp, .log")
        self.skip_ext_input.setMaximumWidth(260)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filter duplicate results by name or path...")
        self.search_input.textChanged.connect(self.apply_tree_filter)

        btn_export_dup = QPushButton("Export Scan Report")
        btn_export_dup.clicked.connect(self.export_duplicate_report)

        filter_layout.addWidget(self.chk_skip_hidden)
        filter_layout.addWidget(QLabel("Skip Exts:"))
        filter_layout.addWidget(self.skip_ext_input)
        filter_layout.addWidget(self.search_input, 1)
        filter_layout.addWidget(btn_export_dup)
        layout.addLayout(filter_layout)

        ctrl_layout = QHBoxLayout()
        self.btn_scan = QPushButton("Start Duplicate Scan")
        self.btn_scan.clicked.connect(self.start_scan)
        self.btn_scan.setEnabled(False)

        self.btn_stop = QPushButton("Stop")
        self.btn_stop.clicked.connect(self.stop_scan)
        self.btn_stop.setEnabled(False)

        self.rule_combo = QComboBox()
        self.rule_combo.addItems(["Keep Oldest (delete newer)", "Keep Newest (delete older)"])

        btn_auto_select = QPushButton("Auto-Select Duplicates")
        btn_auto_select.clicked.connect(self.apply_auto_select_rule)

        btn_clear_checks = QPushButton("Clear Checks")
        btn_clear_checks.clicked.connect(self.clear_checks)

        self.btn_delete_checked = QPushButton("Delete Checked (Recycle Bin)")
        self.btn_delete_checked.setStyleSheet("background-color: #b52b27; color: white; font-weight: bold;")
        self.btn_delete_checked.setEnabled(HAS_SEND2TRASH)
        self.btn_delete_checked.clicked.connect(self.delete_checked_duplicates)

        ctrl_layout.addWidget(self.btn_scan)
        ctrl_layout.addWidget(self.btn_stop)
        ctrl_layout.addSpacing(12)
        ctrl_layout.addWidget(QLabel("Rule:"))
        ctrl_layout.addWidget(self.rule_combo)
        ctrl_layout.addWidget(btn_auto_select)
        ctrl_layout.addWidget(btn_clear_checks)
        ctrl_layout.addStretch()
        ctrl_layout.addWidget(self.btn_delete_checked)
        layout.addLayout(ctrl_layout)

        splitter = QSplitter(Qt.Horizontal)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["File / Duplicate Group", "Size", "Modified"])
        self.tree.setColumnWidth(0, 560)
        self.tree.setColumnWidth(1, 100)
        self.tree.itemClicked.connect(self.on_item_selected)
        self.tree.itemChanged.connect(lambda *_: self.update_tree_summary())
        splitter.addWidget(self.tree)

        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)

        preview_group = QGroupBox("Preview & Details")
        preview_layout = QVBoxLayout(preview_group)
        self.preview_label = QLabel("Select a file to preview")
        self.preview_label.setAlignment(Qt.AlignCenter)
        self.preview_label.setMinimumHeight(250)
        self.preview_text = QTextEdit()
        self.preview_text.setReadOnly(True)
        self.preview_text.hide()
        self.hash_label = QLabel("SHA-256: —")
        self.hash_label.setWordWrap(True)
        self.hash_label.setStyleSheet("color: #57606a; font-size: 11px;")
        preview_layout.addWidget(self.preview_label)
        preview_layout.addWidget(self.preview_text)
        preview_layout.addWidget(self.hash_label)
        right_layout.addWidget(preview_group)

        copy_row = QHBoxLayout()
        btn_copy_path = QPushButton("Copy Path")
        btn_copy_path.clicked.connect(self.copy_selected_path)
        btn_copy_hash = QPushButton("Copy Hash")
        btn_copy_hash.clicked.connect(self.copy_selected_hash)
        copy_row.addWidget(btn_copy_path)
        copy_row.addWidget(btn_copy_hash)
        right_layout.addLayout(copy_row)

        btn_open = QPushButton("Open File Externally")
        btn_open.clicked.connect(self.open_selected)
        btn_trash = QPushButton("Move Selected to Recycle Bin")
        btn_trash.setStyleSheet("background-color: #d9534f; color: white; font-weight: bold;")
        btn_trash.setEnabled(HAS_SEND2TRASH)
        btn_trash.clicked.connect(self.trash_selected)

        right_layout.addWidget(btn_open)
        right_layout.addWidget(btn_trash)
        splitter.addWidget(right_panel)
        splitter.setSizes([740, 460])
        layout.addWidget(splitter)

    def setup_org_tab(self):
        layout = QVBoxLayout(self.org_tab)
        info = QLabel(
            "Automatically sorts files in the selected folder into subfolders:\n"
            "• Images, Videos, Audio, Archives, Code, Executables\n"
            "• Documents/PDFs, Documents/Word_Text, Documents/Spreadsheets, Documents/Presentations\n"
            "Every run saves a JSON log so you can undo with one click."
        )
        layout.addWidget(info)

        btn_preview_org = QPushButton("Preview Organization")
        btn_preview_org.clicked.connect(lambda: self.run_organize(dry_run=True))
        btn_apply_org = QPushButton("Organize Files Now")
        btn_apply_org.setStyleSheet("background-color: #5cb85c; color: white; font-weight: bold;")
        btn_apply_org.clicked.connect(lambda: self.run_organize(dry_run=False))

        self.btn_undo_org = QPushButton("Undo Last Organize")
        self.btn_undo_org.setEnabled(False)
        self.btn_undo_org.clicked.connect(self.run_undo_organize)

        btn_clean_empty = QPushButton("Clean Empty Subfolders")
        btn_clean_empty.clicked.connect(self.clean_empty_subfolders)

        btn_export_org = QPushButton("Export Move Log")
        btn_export_org.clicked.connect(self.export_organize_report)

        btn_row = QHBoxLayout()
        btn_row.addWidget(btn_preview_org)
        btn_row.addWidget(btn_apply_org)
        btn_row.addWidget(self.btn_undo_org)
        btn_row.addWidget(btn_clean_empty)
        btn_row.addWidget(btn_export_org)
        layout.addLayout(btn_row)

        self.org_log = QTextEdit()
        self.org_log.setReadOnly(True)
        layout.addWidget(self.org_log)

    def setup_guide_tab(self):
        layout = QVBoxLayout(self.guide_tab)
        browser = QTextBrowser()
        browser.setHtml(FEATURE_GUIDE_HTML)
        layout.addWidget(browser)

    def show_help_dialog(self):
        HelpDialog(self).exec_()

    def show_about_dialog(self):
        QMessageBox.about(
            self,
            f"About {APP_NAME}",
            f"<b>{APP_NAME}</b> v{APP_VERSION}<br>"
            "Multi-threaded duplicate finder (SHA-256) and reversible folder organizer.<br>"
            f"Config file: <code>{CONFIG_PATH}</code>",
        )

    def refresh_undo_state(self):
        has_log = bool(self.selected_dir and get_latest_log_path(self.selected_dir))
        self.btn_undo_org.setEnabled(has_log)

    def set_selected_folder(self, folder):
        if is_protected_path(folder):
            reply = QMessageBox.warning(
                self,
                "Protected System Folder",
                f"'{folder}' is a system/root folder. Scanning or organizing it is risky.\n\nContinue anyway?",
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return
        self.selected_dir = folder
        self.dir_label.setText(folder)
        self.btn_scan.setEnabled(True)
        self.refresh_undo_state()
        self.persist_current_config()
        self.statusBar().showMessage(f"Selected: {folder}")

    def select_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Folder", self.selected_dir or "")
        if folder:
            self.set_selected_folder(folder)

    def parse_skip_exts(self):
        raw = self.skip_ext_input.text().split(",")
        exts = set()
        for token in raw:
            ext = token.strip().lower()
            if ext:
                exts.add(ext if ext.startswith(".") else f".{ext}")
        return exts

    def start_scan(self):
        if not self.selected_dir or not os.path.isdir(self.selected_dir):
            QMessageBox.warning(self, "No Folder", "Please select a valid folder first.")
            return
        if self.scanner_thread and self.scanner_thread.isRunning():
            return

        self.persist_current_config()
        self.tree.clear()
        self.last_duplicates = {}
        self.scan_cancelled = False
        self.hash_label.setText("SHA-256: —")
        self.progress_bar.setValue(0)
        self.update_tree_summary()
        self.btn_scan.setEnabled(False)
        self.btn_stop.setEnabled(True)

        self.scanner_thread = DuplicateScannerThread(
            self.selected_dir,
            skip_hidden=self.chk_skip_hidden.isChecked(),
            skip_exts=self.parse_skip_exts(),
        )
        self.scanner_thread.progress.connect(self.on_scan_progress)
        self.scanner_thread.finished_scan.connect(self.display_duplicates)
        self.scanner_thread.start()

    def on_scan_progress(self, msg, pct):
        self.statusBar().showMessage(msg)
        self.progress_bar.setValue(pct)

    def stop_scan(self):
        if self.scanner_thread and self.scanner_thread.isRunning():
            self.scan_cancelled = True
            self.scanner_thread.stop()
            self.statusBar().showMessage("Stopping scan...")
            self.btn_stop.setEnabled(False)

    def update_tree_summary(self):
        wasted_bytes = 0
        group_count = 0
        checked_count = 0

        for i in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(i)
            child_count = group.childCount()
            if child_count > 1:
                group_count += 1
                size_val = group.data(1, Qt.UserRole) or 0
                wasted_bytes += size_val * (child_count - 1)
            for j in range(child_count):
                if group.child(j).checkState(0) == Qt.Checked:
                    checked_count += 1

        self.wasted_label.setText(
            f"Recoverable Space: {format_size(wasted_bytes)}  |  "
            f"Duplicate Groups: {group_count}  |  Checked: {checked_count}"
        )

    def display_duplicates(self, duplicates):
        if self.scanner_thread:
            self.scanner_thread.wait()
            self.scanner_thread = None

        self.btn_scan.setEnabled(bool(self.selected_dir))
        self.btn_stop.setEnabled(False)
        self.last_duplicates = duplicates

        if self.scan_cancelled:
            self.progress_bar.setValue(0)
            self.statusBar().showMessage("Scan stopped.")
            return

        if not duplicates:
            self.update_tree_summary()
            QMessageBox.information(self, "Scan Complete", "No duplicate files found!")
            return

        self.tree.blockSignals(True)
        for idx, (file_hash, paths) in enumerate(duplicates.items(), 1):
            valid_paths = [p for p in paths if os.path.exists(p)]
            if len(valid_paths) < 2:
                continue
            try:
                size = os.path.getsize(valid_paths[0])
            except OSError:
                continue
            wasted = size * (len(valid_paths) - 1)
            group_item = QTreeWidgetItem(
                self.tree,
                [f"Group {idx} ({len(valid_paths)} copies, saves {format_size(wasted)})", format_size(size), ""],
            )
            group_item.setData(1, Qt.UserRole, size)
            group_item.setExpanded(True)
            for p in valid_paths:
                try:
                    mtime = os.path.getmtime(p)
                    mtime_str = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
                except OSError:
                    mtime = 0.0
                    mtime_str = "Unknown"
                child = QTreeWidgetItem(group_item, [p, format_size(size), mtime_str])
                child.setFlags(child.flags() | Qt.ItemIsUserCheckable)
                child.setCheckState(0, Qt.Unchecked)
                child.setData(0, Qt.UserRole, p)
                child.setData(1, Qt.UserRole, file_hash)
                child.setData(2, Qt.UserRole, mtime)
        self.tree.blockSignals(False)

        self.apply_tree_filter()
        self.update_tree_summary()

    def apply_tree_filter(self):
        query = self.search_input.text().strip().lower()
        for i in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(i)
            any_visible = False
            for j in range(group.childCount()):
                child = group.child(j)
                path_text = (child.data(0, Qt.UserRole) or "").lower()
                match = not query or query in path_text
                child.setHidden(not match)
                if match:
                    any_visible = True
            group.setHidden(not any_visible)

    def apply_auto_select_rule(self):
        self.persist_current_config()
        keep_oldest = self.rule_combo.currentIndex() == 0
        selected_count = 0

        self.tree.blockSignals(True)
        for i in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(i)
            children = [group.child(j) for j in range(group.childCount())]
            if len(children) < 2:
                continue
            survivor = (
                min(children, key=lambda c: c.data(2, Qt.UserRole) or 0.0)
                if keep_oldest
                else max(children, key=lambda c: c.data(2, Qt.UserRole) or 0.0)
            )
            for child in children:
                if child is survivor:
                    child.setCheckState(0, Qt.Unchecked)
                else:
                    child.setCheckState(0, Qt.Checked)
                    selected_count += 1
        self.tree.blockSignals(False)

        self.update_tree_summary()
        self.statusBar().showMessage(f"Auto-selected {selected_count} duplicate files for deletion.")

    def clear_checks(self):
        self.tree.blockSignals(True)
        for i in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(i)
            for j in range(group.childCount()):
                group.child(j).setCheckState(0, Qt.Unchecked)
        self.tree.blockSignals(False)
        self.update_tree_summary()
        self.statusBar().showMessage("Cleared all duplicate checkboxes.")

    def delete_checked_duplicates(self):
        if not HAS_SEND2TRASH:
            return
        checked_items = [
            (group, group.child(j))
            for i in range(self.tree.topLevelItemCount())
            for group in [self.tree.topLevelItem(i)]
            for j in range(group.childCount())
            if group.child(j).checkState(0) == Qt.Checked
        ]
        if not checked_items:
            QMessageBox.information(self, "Nothing Selected", "Check one or more duplicate files first.")
            return

        reply = QMessageBox.question(
            self,
            "Confirm Batch Delete",
            f"Move {len(checked_items)} checked duplicate file(s) to the Recycle Bin?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return

        deleted = 0
        self.tree.blockSignals(True)
        for group, child in checked_items:
            path = child.data(0, Qt.UserRole)
            try:
                send2trash(path)
                group.removeChild(child)
                deleted += 1
            except Exception as e:
                QMessageBox.warning(self, "Delete Error", f"Could not delete {path}:\n{e}")

        for i in reversed(range(self.tree.topLevelItemCount())):
            group = self.tree.topLevelItem(i)
            if group.childCount() <= 1:
                self.tree.takeTopLevelItem(i)
        self.tree.blockSignals(False)

        self.update_tree_summary()
        self.statusBar().showMessage(f"Moved {deleted} file(s) to Recycle Bin.")

    def on_item_selected(self, item):
        path = item.data(0, Qt.UserRole)
        file_hash = item.data(1, Qt.UserRole)
        if not path or not os.path.exists(path):
            self.preview_text.hide()
            self.preview_label.show()
            self.preview_label.setText("Select a file row to preview")
            self.hash_label.setText("SHA-256: —")
            return

        self.hash_label.setText(f"SHA-256: {file_hash or 'N/A'}")
        ext = os.path.splitext(path)[1].lower()
        if ext in [".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif"]:
            self.preview_text.hide()
            self.preview_label.show()
            pixmap = QPixmap(path)
            self.preview_label.setPixmap(pixmap.scaled(400, 320, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        elif ext in [".txt", ".py", ".cpp", ".java", ".md", ".json", ".csv", ".log", ".html", ".css", ".js"]:
            self.preview_label.hide()
            self.preview_text.show()
            try:
                with open(path, "r", encoding="utf-8", errors="ignore") as f:
                    self.preview_text.setPlainText(f.read(4000))
            except Exception as e:
                self.preview_text.setPlainText(f"Could not read file: {e}")
        else:
            self.preview_text.hide()
            self.preview_label.show()
            self.preview_label.setText(f"No inline preview for {ext}\nClick 'Open File Externally' to view.")

    def copy_selected_path(self):
        item = self.tree.currentItem()
        path = item.data(0, Qt.UserRole) if item else None
        if path:
            QApplication.clipboard().setText(path)
            self.statusBar().showMessage("Copied file path to clipboard.")

    def copy_selected_hash(self):
        item = self.tree.currentItem()
        file_hash = item.data(1, Qt.UserRole) if item else None
        if file_hash:
            QApplication.clipboard().setText(file_hash)
            self.statusBar().showMessage("Copied SHA-256 hash to clipboard.")

    def open_selected(self):
        item = self.tree.currentItem()
        if item and item.data(0, Qt.UserRole):
            open_file_externally(item.data(0, Qt.UserRole))

    def trash_selected(self):
        if not HAS_SEND2TRASH:
            return
        item = self.tree.currentItem()
        if not item or not item.data(0, Qt.UserRole):
            return
        path = item.data(0, Qt.UserRole)
        reply = QMessageBox.question(
            self, "Confirm Delete", f"Move this file to the Recycle Bin?\n\n{path}", QMessageBox.Yes | QMessageBox.No
        )
        if reply == QMessageBox.Yes:
            try:
                send2trash(path)
                parent = item.parent()
                self.tree.blockSignals(True)
                if parent:
                    parent.removeChild(item)
                    if parent.childCount() <= 1:
                        self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(parent))
                self.tree.blockSignals(False)
                self.update_tree_summary()
                self.statusBar().showMessage(f"Moved to Recycle Bin: {path}")
            except Exception as e:
                QMessageBox.critical(self, "Error", f"Failed to delete file:\n{e}")

    def export_duplicate_report(self):
        if not self.last_duplicates:
            QMessageBox.information(self, "No Data", "Run a duplicate scan first.")
            return
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Export Duplicate Report", "duplicates_report.csv", "CSV Files (*.csv);;JSON Files (*.json)"
        )
        if not out_path:
            return
        if out_path.lower().endswith(".json"):
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(self.last_duplicates, f, indent=2)
        else:
            with open(out_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(["sha256", "size_bytes", "path"])
                for file_hash, paths in self.last_duplicates.items():
                    size = os.path.getsize(paths[0]) if paths and os.path.exists(paths[0]) else 0
                    for p in paths:
                        writer.writerow([file_hash, size, p])
        self.statusBar().showMessage(f"Exported duplicate report to {out_path}")

    def run_organize(self, dry_run=True):
        if not self.selected_dir:
            QMessageBox.warning(self, "No Folder", "Please select a folder first.")
            return
        actions, log_path = organize_folder(self.selected_dir, dry_run=dry_run)
        self.last_org_actions = actions
        self.org_log.clear()
        if not actions:
            self.org_log.setPlainText("No loose files found in the root of this folder.")
            self.refresh_undo_state()
            return
        header = "[DRY RUN PREVIEW]" if dry_run else "[COMPLETED]"
        lines = [f"{header} {len(actions)} files processed:"]
        if log_path:
            lines.append(f"Undo log saved: {log_path}")
        lines.append("")
        for src, _, cat in actions:
            lines.append(f"  {os.path.basename(src)}  -->  {cat}/")
        self.org_log.setPlainText("\n".join(lines))
        self.refresh_undo_state()

    def run_undo_organize(self):
        if not self.selected_dir:
            return
        reverted, log_path, status = undo_last_organize(self.selected_dir)
        lines = [f"[UNDO] {status}"]
        if log_path:
            lines.append(f"Log used: {os.path.basename(log_path)}")
        for _, restore_path in reverted:
            lines.append(f"  {os.path.basename(restore_path)}  <--  {restore_path}")
        self.org_log.setPlainText("\n".join(lines))
        self.refresh_undo_state()
        self.statusBar().showMessage(status)

    def clean_empty_subfolders(self):
        if not self.selected_dir:
            QMessageBox.warning(self, "No Folder", "Please select a folder first.")
            return
        empty_dirs = find_empty_folders(self.selected_dir)
        if not empty_dirs:
            QMessageBox.information(self, "Clean", "No empty subfolders found.")
            return
        reply = QMessageBox.question(
            self,
            "Remove Empty Folders",
            f"Remove {len(empty_dirs)} empty subfolder(s)?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        removed = 0
        for d in empty_dirs:
            try:
                os.rmdir(d)
                removed += 1
            except OSError:
                continue
        self.statusBar().showMessage(f"Removed {removed} empty subfolder(s).")

    def export_organize_report(self):
        if not self.last_org_actions:
            QMessageBox.information(self, "No Data", "Preview or run organization first.")
            return
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Export Move Log", "organize_report.csv", "CSV Files (*.csv);;JSON Files (*.json)"
        )
        if not out_path:
            return
        rows = [{"src": s, "dst": d, "category": c} for s, d, c in self.last_org_actions]
        if out_path.lower().endswith(".json"):
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(rows, f, indent=2)
        else:
            with open(out_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=["src", "dst", "category"])
                writer.writeheader()
                writer.writerows(rows)
        self.statusBar().showMessage(f"Exported move log to {out_path}")

    def closeEvent(self, event):
        self.persist_current_config()
        if self.scanner_thread and self.scanner_thread.isRunning():
            self.scan_cancelled = True
            self.scanner_thread.stop()
            self.scanner_thread.wait(3000)
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = SmartFileManager()
    window.show()
    sys.exit(app.exec_())
