"""MixSim Launcher & Workspace View.

1. MixSimWindow opens with the MixSim banner to create or select a workspace.
2. Selecting/creating a workspace opens a persistent WorkspaceWindow listing
   schematics, Verilog RTL files, waveforms, and saved sessions.
3. Double-clicking any schematic or waveform opens it in its own window
   without closing the WorkspaceWindow; multiple schematics run independently.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile

from PyQt6 import sip
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtGui import QFont, QIcon, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

_GUI_DIR = Path(__file__).resolve().parent
if str(_GUI_DIR) not in sys.path:
    sys.path.insert(0, str(_GUI_DIR))

from waveform_viewer import DARK_STYLESHEET  # noqa: E402
from workspace import (  # noqa: E402
    SPICE_EXTS,
    VERILOG_EXTS,
    WORKSPACE_FILE,
    WORKSPACE_FILE_V2,
    Workspace,
    create_workspace,
    init_workspace,
    open_workspace,
    set_window_app_id,
)

ROOT = _GUI_DIR.parent
_ICON_EXT = ".ico" if sys.platform == "win32" else ".png"
APP_ICON = ROOT / "img" / f"mixsim{_ICON_EXT}"
WORKSPACE_ICON = ROOT / "img" / f"workspace{_ICON_EXT}"
BANNER_IMAGE = ROOT / "img" / "banner.png"
_CLI_NAME = "mixsim.exe" if sys.platform == "win32" else "mixsim"
CLI = next(
    (p for p in (ROOT / "bin" / _CLI_NAME, ROOT / "build" / _CLI_NAME) if p.exists()),
    ROOT / "build" / _CLI_NAME,
)
SAMPLE_NETLIST = ROOT / "examples" / "rc_clk.cir"
DEFAULT_VERILOG = """module clk_div(input logic clk, output logic q);
    always_ff @(posedge clk) q <= ~q;
endmodule
"""
MAX_RECENT_WORKSPACES = 8


class RawToolsWindow(QMainWindow):
    """Optional standalone window for running raw SPICE netlists or Verilog checks."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("MixSim — Advanced Netlist & HDL Tool")
        if APP_ICON.exists():
            self.setWindowIcon(QIcon(str(APP_ICON)))
        self.resize(820, 560)
        self.setStyleSheet(DARK_STYLESHEET)

        root = QWidget()
        layout = QVBoxLayout(root)
        info = QLabel("Optional low-level tool for testing standalone SPICE netlists or Verilog modules.")
        info.setStyleSheet("color: #8ea0b8;")
        layout.addWidget(info)

        self.tabs = QTabWidget()
        self.netlist_edit = QPlainTextEdit()
        self.netlist_edit.setFont(QFont("Consolas", 10))
        self.netlist_edit.setPlainText(
            SAMPLE_NETLIST.read_text(encoding="utf-8") if SAMPLE_NETLIST.exists() else ""
        )
        self.verilog_edit = QPlainTextEdit()
        self.verilog_edit.setFont(QFont("Consolas", 10))
        self.verilog_edit.setPlainText(DEFAULT_VERILOG)
        self.tabs.addTab(self.netlist_edit, "SPICE Netlist")
        self.tabs.addTab(self.verilog_edit, "Verilog Module")
        layout.addWidget(self.tabs, stretch=2)

        btns = QHBoxLayout()
        for label, handler in (
            ("Check Netlist Syntax", self.parse_netlist),
            ("Run Analog Test (ngspice)", self.run_ngspice),
            ("Check Verilog (Verilator)", self.run_verilator),
        ):
            b = QPushButton(label)
            b.clicked.connect(handler)
            btns.addWidget(b)
        btns.addStretch(1)
        layout.addLayout(btns)

        layout.addWidget(QLabel("Output"))
        self.output = QPlainTextEdit()
        self.output.setFont(QFont("Consolas", 9))
        self.output.setReadOnly(True)
        layout.addWidget(self.output, stretch=1)
        self.setCentralWidget(root)

    def _run_cli(self, text: str, suffix: str, args: list[str]) -> None:
        if not CLI.exists():
            self.output.setPlainText(f"CLI binary not found: {CLI}\nBuild the project with cmake first.")
            return
        with tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False, encoding="utf-8") as f:
            f.write(text)
            tmp_path = Path(f.name)
        try:
            proc = subprocess.run(
                [str(CLI), *args, str(tmp_path)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            out = (proc.stdout + proc.stderr).strip()
            self.output.setPlainText(f"[exit {proc.returncode}]\n{out}")
        except Exception as exc:
            self.output.setPlainText(f"Error: {exc}")
        finally:
            tmp_path.unlink(missing_ok=True)

    def parse_netlist(self) -> None:
        self._run_cli(self.netlist_edit.toPlainText(), ".cir", [])

    def run_ngspice(self) -> None:
        self._run_cli(self.netlist_edit.toPlainText(), ".cir", ["--ngspice"])

    def run_verilator(self) -> None:
        self._run_cli(self.verilog_edit.toPlainText(), ".v", ["--verilator"])


class WorkspaceWindow(QMainWindow):
    """Persistent workspace view for opening schematics, RTL, waveforms, and future items."""

    def __init__(
        self,
        workspace: Workspace,
        hub_win: MixSimWindow | None = None,
    ) -> None:
        super().__init__()
        self.workspace = workspace
        self._hub_win = hub_win
        self._schematic_wins: dict[Path, QMainWindow] = {}
        self._symbol_wins: dict[str, QMainWindow] = {}
        self._verilog_wins: dict[Path, QMainWindow] = {}
        self._wf_wins: list[QMainWindow] = []

        self.setWindowTitle(f"MixSim — {workspace.name}")
        ws_icon = WORKSPACE_ICON if WORKSPACE_ICON.exists() else APP_ICON
        if ws_icon.exists():
            self.setWindowIcon(QIcon(str(ws_icon)))
        set_window_app_id(
            self,
            "mixsim.workspace",
            ws_icon if ws_icon.exists() else None,
            f"MixSim Workspace — {workspace.name}",
        )
        self.resize(780, 560)
        self.setStyleSheet(DARK_STYLESHEET)

        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        # Header
        hdr = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.title_lbl = QLabel(workspace.name)
        self.title_lbl.setFont(QFont("Segoe UI", 16, QFont.Weight.Bold))
        self.title_lbl.setStyleSheet("color: #4cc9f0;")
        self.path_lbl = QLabel(str(workspace.root))
        self.path_lbl.setStyleSheet("color: #8ea0b8; font-size: 12px;")
        title_col.addWidget(self.title_lbl)
        title_col.addWidget(self.path_lbl)
        hdr.addLayout(title_col, stretch=1)

        switch_btn = QPushButton("Switch Workspace…")
        switch_btn.clicked.connect(self._open_hub)
        prefs_btn = QPushButton("Preferences…")
        prefs_btn.clicked.connect(self._open_preferences)
        hdr.addWidget(prefs_btn)
        hdr.addWidget(switch_btn)
        layout.addLayout(hdr)

        # Action toolbar
        bar = QHBoxLayout()
        bar.setSpacing(6)
        for label, handler in (
            ("New Schematic…", self.new_schematic),
            ("New Symbol…", self.new_symbol),
            ("New Verilog…", self.new_verilog),
            ("Import File…", self.import_file),
            ("Refresh", self.refresh),
        ):
            b = QPushButton(label)
            b.clicked.connect(handler)
            bar.addWidget(b)
        bar.addStretch(1)
        layout.addLayout(bar)

        # Categorized workspace browser (extensible for future asset types)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Name", "Type"])
        self.tree.setIndentation(18)
        self.tree.setColumnWidth(0, 460)
        self.tree.itemDoubleClicked.connect(self._on_item_activated)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_context_menu)
        layout.addWidget(self.tree, stretch=1)

        # Footer
        footer = QHBoxLayout()
        open_btn = QPushButton("Open Selected")
        open_btn.setStyleSheet(
            "QPushButton { background-color: #1f5f8b; border-color: #4cc9f0; font-weight: bold; }"
            "QPushButton:hover { background-color: #2874a6; }"
        )
        open_btn.clicked.connect(self._open_selected)
        hint = QLabel("Double-click any item to open it — this window stays open.")
        hint.setStyleSheet("color: #8ea0b8;")
        footer.addWidget(open_btn)
        footer.addSpacing(10)
        footer.addWidget(hint)
        footer.addStretch(1)
        layout.addLayout(footer)

        self.setCentralWidget(root)
        self.refresh()
        self.gui_sync = None
        try:
            from gui_sync import GuiSyncBridge

            self.gui_sync = GuiSyncBridge(self)
            self.gui_sync.start()
        except Exception:
            self.gui_sync = None

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.gui_sync is not None:
            self.gui_sync.stop()
        super().closeEvent(event)

    def _open_hub(self) -> None:
        if self._hub_win is None or sip.isdeleted(self._hub_win):
            self._hub_win = MixSimWindow()
        self._hub_win.show()
        self._hub_win.raise_()
        self._hub_win.activateWindow()

    def _sections(self) -> list[tuple[str, str, list[Path]]]:
        """Workspace categories displayed in the tree (v2 + legacy compatible)."""
        ws = self.workspace
        return [
            ("Symbols", "symbol", ws.list_symbols()),
            ("SPICE Models", "spice", ws.list_spice_models()),
            ("Verilog Models", "rtl", ws.list_verilog_models()),
            ("Schematics", "schematic", ws.list_schematics()),
            ("Runs & Waveforms", "waveform", ws.list_runs()),
        ]

    @staticmethod
    def _type_label(path: Path) -> str:
        low = path.name.lower()
        if low.endswith(".symbol.json"):
            return "Symbol"
        if low.endswith(".gtkw.json"):
            return "Waveform Session"
        ext = path.suffix.lower()
        if ext in SPICE_EXTS:
            return "SPICE Model"
        return {
            ".json": "Schematic",
            ".v": "Verilog",
            ".sv": "SystemVerilog",
            ".bin": "Waveform",
            ".mxsw": "Waveform",
        }.get(ext, ext.lstrip(".").upper() or "File")

    def refresh(self) -> None:
        self.tree.clear()
        bold = QFont()
        bold.setBold(True)
        for label, kind, files in self._sections():
            folder = QTreeWidgetItem([f"{label} ({len(files)})", ""])
            folder.setFont(0, bold)
            folder.setData(0, Qt.ItemDataRole.UserRole, ("folder", kind))
            for f in files:
                child = QTreeWidgetItem([f.name, self._type_label(f)])
                child.setData(0, Qt.ItemDataRole.UserRole, ("file", str(f)))
                child.setToolTip(0, str(f))
                folder.addChild(child)
            self.tree.addTopLevelItem(folder)
            folder.setExpanded(True)

    def _on_item_activated(self, item: QTreeWidgetItem, _col: int = 0) -> None:
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if data and data[0] == "file":
            self.open_item(Path(data[1]))

    def _open_selected(self) -> None:
        it = self.tree.currentItem()
        if it is not None:
            self._on_item_activated(it)

    def open_item(self, path: Path) -> QMainWindow | None:
        low = path.name.lower()
        if low.endswith(".symbol.json"):
            return self.open_symbol(path)
        if low.endswith(".gtkw.json"):
            return self.open_waveform_session(path)
        ext = path.suffix.lower()
        if ext == ".json":
            return self.open_schematic(path)
        if ext in SPICE_EXTS:
            return self.open_spice_model(path)
        if ext in VERILOG_EXTS:
            return self.open_verilog(path)
        if ext in (".bin", ".mxsw"):
            return self.open_waveform(path)
        return None

    def _notify_symbols_changed(self) -> None:
        self.refresh()
        for win in list(self._schematic_wins.values()):
            if not sip.isdeleted(win) and hasattr(win, "refresh_symbol_library"):
                win.refresh_symbol_library()

    def open_symbol(self, path: Optional[Path] = None) -> QMainWindow:
        from symbol_editor import SymbolEditorWindow

        # Prune closed/deleted symbol editor windows before adding a new one.
        for k, w in list(self._symbol_wins.items()):
            if sip.isdeleted(w) or not w.isVisible():
                self._symbol_wins.pop(k, None)

        key = str(path.resolve()) if path is not None else ""
        if path is not None:
            existing = self._symbol_wins.get(key)
            if existing is not None and not sip.isdeleted(existing) and existing.isVisible():
                existing.raise_()
                existing.activateWindow()
                return existing
        win = SymbolEditorWindow(workspace=self.workspace, symbol_path=path)
        if not key:
            key = f"__new__:{id(win)}"
        self._symbol_wins[key] = win
        win.symbol_saved.connect(lambda _p, _id: self._notify_symbols_changed())
        win.show()
        win.raise_()
        win.activateWindow()
        return win

    def new_symbol(self) -> QMainWindow:
        return self.open_symbol(None)

    def open_spice_model(self, path: Path) -> QMainWindow:
        win = RawToolsWindow(self)
        win.setWindowTitle(f"MixSim SPICE Model — {path.name}")
        win.netlist_edit.setPlainText(path.read_text(encoding="utf-8", errors="replace"))
        win.tabs.setCurrentIndex(0)
        self._wf_wins.append(win)
        win.show()
        win.raise_()
        win.activateWindow()
        return win

    def _open_preferences(self) -> None:
        from preferences import PreferencesDialog

        dlg = PreferencesDialog(self, on_apply=self._apply_preferences_to_windows)
        dlg.exec()

    def _apply_preferences_to_windows(self, prefs) -> None:
        seen: set[int] = set()
        for win in list(self._schematic_wins.values()):
            if not sip.isdeleted(win) and id(win) not in seen and hasattr(win, "apply_preferences"):
                seen.add(id(win))
                win.apply_preferences(prefs)
        for win in list(self._wf_wins):
            if not sip.isdeleted(win) and hasattr(win, "apply_preferences"):
                win.apply_preferences(prefs)

    def open_schematic(self, path: Path) -> QMainWindow:
        """Open a schematic as a new tab in the currently open editor window (or create one)."""
        from schematic_editor import SchematicEditorWindow

        resolved = path.resolve()
        # Clean up dead references first.
        for k in list(self._schematic_wins):
            w = self._schematic_wins[k]
            if sip.isdeleted(w) or not w.isVisible():
                del self._schematic_wins[k]

        existing = self._schematic_wins.get(resolved)
        if existing is not None and not sip.isdeleted(existing) and existing.isVisible():
            existing.load_file(resolved, check_dirty=False, in_new_tab=True)
            existing.raise_()
            existing.activateWindow()
            return existing

        # Reuse any open schematic editor window belonging to this workspace as a tabbed host.
        host = next(
            (w for w in self._schematic_wins.values() if not sip.isdeleted(w) and w.isVisible()),
            None,
        )
        if host is not None:
            host.load_file(resolved, check_dirty=False, in_new_tab=True)
            self._schematic_wins[resolved] = host
            host.raise_()
            host.activateWindow()
            return host

        win = SchematicEditorWindow(resolved, workspace=self.workspace)
        win.file_saved.connect(lambda _p: self.refresh())
        win.simulation_finished.connect(lambda _p: self.refresh())
        self._schematic_wins[resolved] = win
        win.show()
        win.raise_()
        win.activateWindow()
        return win

    def open_verilog(self, path: Path) -> QMainWindow:
        from schematic_editor import VerilogEditorWindow

        resolved = path.resolve()
        existing = self._verilog_wins.get(resolved)
        if existing is not None and not sip.isdeleted(existing) and existing.isVisible():
            existing.raise_()
            existing.activateWindow()
            return existing
        win = VerilogEditorWindow(resolved)
        win.file_saved.connect(lambda _p: self.refresh())
        self._verilog_wins[resolved] = win
        win.show()
        win.raise_()
        win.activateWindow()
        return win

    def open_waveform(self, path: Path) -> QMainWindow:
        from waveform_viewer import WaveformAnalyzerWindow

        win = WaveformAnalyzerWindow(path.resolve())
        self._wf_wins.append(win)
        win.show()
        win.raise_()
        win.activateWindow()
        return win

    def open_waveform_session(self, session_path: Path) -> QMainWindow | None:
        from waveform_viewer import WaveformAnalyzerWindow

        try:
            data = json.loads(session_path.read_text(encoding="utf-8"))
        except Exception as exc:
            QMessageBox.critical(self, "Session Error", str(exc))
            return None
        win = WaveformAnalyzerWindow()
        src = data.get("source_file", "")
        if src and Path(src).is_file():
            win.load_file(src)
        win.apply_session_dict(data)
        self._wf_wins.append(win)
        win.show()
        win.raise_()
        win.activateWindow()
        return win

    def new_schematic(self) -> None:
        from schematic_editor import _NewSchematicDialog, starter_doc_for_template

        dlg = _NewSchematicDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name, template = dlg.values()
        if not name:
            return
        try:
            doc = starter_doc_for_template(template)
            doc.title = name
            path = self.workspace.create_schematic(name, doc.to_json_string())
        except Exception as exc:
            QMessageBox.warning(self, "Create Failed", str(exc))
            return
        self.refresh()
        self.open_schematic(path)

    def new_verilog(self) -> None:
        name, ok = QInputDialog.getText(self, "New Verilog Module", "Module / file name:")
        if not ok or not name.strip():
            return
        try:
            path = self.workspace.create_verilog(name.strip())
        except Exception as exc:
            QMessageBox.warning(self, "Create Failed", str(exc))
            return
        self.refresh()
        self.open_verilog(path)

    def import_file(self) -> None:
        src, _ = QFileDialog.getOpenFileName(
            self,
            "Import into Workspace",
            "",
            "Project Files (*.json *.symbol.json *.lib *.sub *.cir *.sp *.mod *.inc *.v *.sv);;All Files (*)",
        )
        if not src:
            return
        try:
            self.workspace.import_file(Path(src))
        except Exception as exc:
            QMessageBox.warning(self, "Import Failed", str(exc))
            return
        self._notify_symbols_changed()

    def _duplicate_schematic(self, path: Path) -> None:
        name, ok = QInputDialog.getText(
            self, "Duplicate Schematic", "New schematic name:", text=f"{path.stem}_copy"
        )
        if not ok or not name.strip():
            return
        try:
            dst = self.workspace.create_schematic(name.strip(), path.read_text(encoding="utf-8"))
        except Exception as exc:
            QMessageBox.warning(self, "Duplicate Failed", str(exc))
            return
        self.refresh()
        self.open_schematic(dst)

    def _rename_file(self, path: Path) -> None:
        new_name, ok = QInputDialog.getText(self, "Rename", "New name:", text=path.stem)
        if not ok or not new_name.strip():
            return
        try:
            dst = self.workspace.rename_file(path, new_name.strip())
        except Exception as exc:
            QMessageBox.warning(self, "Rename Failed", str(exc))
            return
        resolved = path.resolve()
        win = self._schematic_wins.pop(resolved, None)
        if win is not None and not sip.isdeleted(win):
            for t in getattr(win, "_tabs", []):
                if t.path and t.path.resolve() == resolved:
                    t.path = dst
                    win._update_tab_label(t)
            win._update_title()
            self._schematic_wins[dst.resolve()] = win
        self.refresh()

    def _delete_file(self, path: Path) -> None:
        ans = QMessageBox.question(self, "Delete File", f"Delete '{path.name}' from disk?")
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            self.workspace.delete_file(path)
        except Exception as exc:
            QMessageBox.warning(self, "Delete Failed", str(exc))
            return
        resolved = path.resolve()
        win = self._schematic_wins.pop(resolved, None)
        if win is not None and not sip.isdeleted(win):
            tabs = getattr(win, "_tabs", [])
            if len(tabs) > 1:
                for i, t in enumerate(list(tabs)):
                    if t.path and t.path.resolve() == resolved:
                        win.sch_tabs.removeTab(i)
                        tabs.pop(i)
                        if not sip.isdeleted(t.undo_stack):
                            win.undo_group.removeStack(t.undo_stack)
                        t.view.deleteLater()
                        win._persist_open_tabs()
                        win._update_title()
                        break
            else:
                win.close()
        self.refresh()

    def _on_context_menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        data = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        menu = QMenu(self)
        if data and data[0] == "file":
            fpath = Path(data[1])
            low = fpath.name.lower()
            if low.endswith(".symbol.json"):
                menu.addAction("Edit Symbol", lambda: self.open_symbol(fpath))
            elif low.endswith(".json") and not low.endswith(".gtkw.json"):
                menu.addAction("Open", lambda: self.open_schematic(fpath))
                menu.addAction("Duplicate…", lambda: self._duplicate_schematic(fpath))
            elif fpath.suffix.lower() in SPICE_EXTS:
                menu.addAction("View / Test", lambda: self.open_spice_model(fpath))
            elif low.endswith((".v", ".sv")):
                menu.addAction("Edit", lambda: self.open_verilog(fpath))
            elif low.endswith((".bin", ".mxsw")):
                menu.addAction("Open Waveform", lambda: self.open_waveform(fpath))
            else:
                menu.addAction("Open", lambda: self.open_item(fpath))
            menu.addSeparator()
            menu.addAction("Rename…", lambda: self._rename_file(fpath))
            menu.addAction("Delete", lambda: self._delete_file(fpath))
        else:
            menu.addAction("New Schematic…", self.new_schematic)
            menu.addAction("New Symbol…", self.new_symbol)
            menu.addAction("New Verilog…", self.new_verilog)
            menu.addAction("Import File…", self.import_file)
        menu.exec(self.tree.viewport().mapToGlobal(pos))


class MixSimWindow(QMainWindow):
    """Startup launcher with MixSim banner for creating or selecting a workspace."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("MixSim — Project Hub")
        if APP_ICON.exists():
            self.setWindowIcon(QIcon(str(APP_ICON)))
        set_window_app_id(
            self,
            "mixsim.launcher",
            APP_ICON if APP_ICON.exists() else None,
            "MixSim",
        )
        self.resize(740, 620)
        self.setStyleSheet(DARK_STYLESHEET)

        self.settings = QSettings("MixSim", "SchematicEditor")
        self._workspace_wins: dict[Path, WorkspaceWindow] = {}
        self._wf_wins: list[QMainWindow] = []

        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        # Banner header
        self.banner_lbl = QLabel()
        self.banner_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.banner_lbl.setStyleSheet(
            "background-color: #0d1d2d; border: 1px solid #243b55; border-radius: 6px; padding: 0px;"
        )
        self._banner_pixmap = QPixmap(str(BANNER_IMAGE)) if BANNER_IMAGE.exists() else QPixmap()
        if not self._banner_pixmap.isNull():
            self.banner_lbl.setPixmap(
                self._banner_pixmap.scaledToWidth(
                    700, Qt.TransformationMode.SmoothTransformation
                )
            )
            self.banner_lbl.setScaledContents(False)
        else:
            self.banner_lbl.setText("MixSim")
            self.banner_lbl.setFont(QFont("Segoe UI", 24, QFont.Weight.Bold))
            self.banner_lbl.setStyleSheet(
                "color: #4cc9f0; background-color: #0d1d2d; border-radius: 6px; padding: 24px;"
            )
        layout.addWidget(self.banner_lbl)

        action_row = QHBoxLayout()
        action_row.setSpacing(10)
        new_btn = QPushButton("Create New Workspace…")
        new_btn.setMinimumHeight(40)
        new_btn.setStyleSheet(
            "QPushButton { background-color: #1f5f8b; border-color: #4cc9f0; font-weight: bold; font-size: 13px; }"
            "QPushButton:hover { background-color: #2874a6; }"
        )
        new_btn.clicked.connect(self.create_new_workspace)

        open_btn = QPushButton("Open Existing Workspace…")
        open_btn.setMinimumHeight(40)
        open_btn.clicked.connect(self.open_existing_workspace)

        action_row.addWidget(new_btn, stretch=1)
        action_row.addWidget(open_btn, stretch=1)
        layout.addLayout(action_row)

        recent_hdr = QLabel("Recent Workspaces")
        recent_hdr.setStyleSheet("color: #9fb0c7; font-weight: bold; margin-top: 4px;")
        layout.addWidget(recent_hdr)

        self.recent_list = QListWidget()
        self.recent_list.itemDoubleClicked.connect(self._open_recent_item)
        layout.addWidget(self.recent_list, stretch=1)

        footer = QHBoxLayout()
        open_sel_btn = QPushButton("Open Selected")
        open_sel_btn.clicked.connect(self._open_selected_recent)
        wf_btn = QPushButton("Open Waveform File…")
        wf_btn.clicked.connect(self.open_waveform_analyzer)
        footer.addWidget(open_sel_btn)
        footer.addStretch(1)
        footer.addWidget(wf_btn)
        layout.addLayout(footer)

        self.setCentralWidget(root)
        self._refresh_recents()

    def _recent_workspaces(self) -> list[str]:
        raw = self.settings.value("recent_workspaces", [])
        if isinstance(raw, str):
            raw = [raw] if raw else []
        return [p for p in raw if Path(p).is_dir()][:MAX_RECENT_WORKSPACES]

    def _add_recent_workspace(self, ws_root: Path) -> None:
        resolved = str(ws_root.resolve())
        items = [resolved] + [p for p in self._recent_workspaces() if p != resolved]
        self.settings.setValue("recent_workspaces", items[:MAX_RECENT_WORKSPACES])

    def _refresh_recents(self) -> None:
        self.recent_list.clear()
        recents = self._recent_workspaces()
        if not recents:
            placeholder = QListWidgetItem("No recent workspaces yet — click 'Create New Workspace…' to begin.")
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            self.recent_list.addItem(placeholder)
            return
        for p_str in recents:
            p = Path(p_str)
            sch_dir = p / "schematics"
            n_sch = len(list(sch_dir.glob("*.json"))) if sch_dir.is_dir() else 0
            label = f"{p.name}   —   {n_sch} schematic{'s' if n_sch != 1 else ''}\n{p}"
            it = QListWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, p_str)
            self.recent_list.addItem(it)

    def _launch_workspace(self, ws_or_path: Workspace | Path) -> WorkspaceWindow:
        if isinstance(ws_or_path, Workspace):
            ws = ws_or_path
        else:
            p = Path(ws_or_path)
            has_ws = (p / WORKSPACE_FILE_V2).is_file() or (p / WORKSPACE_FILE).is_file() or (
                p.is_file() and p.name in (WORKSPACE_FILE_V2, WORKSPACE_FILE)
            )
            ws = open_workspace(p) if has_ws else init_workspace(p)
        resolved = ws.root.resolve()
        self._add_recent_workspace(resolved)
        self._refresh_recents()

        existing = self._workspace_wins.get(resolved)
        if existing is not None and not sip.isdeleted(existing) and existing.isVisible():
            existing.refresh()
            existing.raise_()
            existing.activateWindow()
            return existing

        win = WorkspaceWindow(ws, hub_win=self)
        self._workspace_wins[resolved] = win
        win.show()
        win.raise_()
        win.activateWindow()
        return win

    def create_new_workspace(self) -> None:
        from schematic_editor import _NewWorkspaceDialog, starter_doc_for_template

        default_parent = Path(str(self.settings.value("last_ws_parent", str(Path.home() / "MixSimWorkspaces"))))
        dlg = _NewWorkspaceDialog(default_parent, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        parent_dir, name, template = dlg.values()
        try:
            ws = create_workspace(
                parent_dir,
                name,
                starter_doc_for_template(template).to_json_string(),
            )
        except Exception as exc:
            QMessageBox.critical(self, "Workspace Error", str(exc))
            return
        self.settings.setValue("last_ws_parent", str(parent_dir))
        self._launch_workspace(ws)

    def open_existing_workspace(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Open MixSim Workspace Folder")
        if not folder:
            return
        p = Path(folder)
        try:
            if (p / WORKSPACE_FILE_V2).is_file() or (p / WORKSPACE_FILE).is_file():
                ws = open_workspace(p)
            else:
                ans = QMessageBox.question(
                    self,
                    "Initialize Workspace",
                    f"No {WORKSPACE_FILE_V2} found in:\n{p}\n\nInitialize this folder as a MixSim workspace?",
                )
                if ans != QMessageBox.StandardButton.Yes:
                    return
                ws = init_workspace(p)
        except Exception as exc:
            QMessageBox.critical(self, "Workspace Error", str(exc))
            return
        self._launch_workspace(ws)

    def _open_selected_recent(self) -> None:
        it = self.recent_list.currentItem()
        if it is not None:
            self._open_recent_item(it)

    def _open_recent_item(self, item: QListWidgetItem) -> None:
        path = item.data(Qt.ItemDataRole.UserRole)
        if path:
            try:
                self._launch_workspace(Path(path))
            except Exception as exc:
                QMessageBox.critical(self, "Workspace Error", str(exc))

    def open_waveform_analyzer(self) -> None:
        from waveform_viewer import WaveformAnalyzerWindow

        path, _ = QFileDialog.getOpenFileName(
            self, "Open Waveform File", "", "MixSim Waveform (*.bin *.mxsw);;All Files (*)"
        )
        if not path:
            return
        win = WaveformAnalyzerWindow(path)
        self._wf_wins.append(win)
        win.show()


if __name__ == "__main__":
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("mixsim.app")
    app = QApplication(sys.argv)
    if APP_ICON.exists():
        app.setWindowIcon(QIcon(str(APP_ICON)))
    win = MixSimWindow()
    if len(sys.argv) > 1:
        p = Path(sys.argv[1])
        if p.is_dir() or p.name in (WORKSPACE_FILE_V2, WORKSPACE_FILE):
            win._launch_workspace(p)
        else:
            win.show()
    else:
        win.show()
    sys.exit(app.exec())
