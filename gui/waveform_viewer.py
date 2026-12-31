"""MixSim Waveform Analyzer (Data Display)."""

from __future__ import annotations

import ast
import fnmatch
import json
import math
import operator
import os
import re
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

_GUI_DIR = Path(__file__).resolve().parent
if str(_GUI_DIR) not in sys.path:
    sys.path.insert(0, str(_GUI_DIR))

from workspace import set_window_app_id  # noqa: E402
from preferences import MixSimPreferences, PreferencesDialog, load_preferences  # noqa: E402

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QFont,
    QIcon,
    QKeySequence,
    QPainter,
    QPen,
    QPolygonF,
)
from PyQt6.QtOpenGLWidgets import QOpenGLWidget
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDockWidget,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollBar,
    QSizePolicy,
    QSpinBox,
    QStatusBar,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QToolBar,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

# Use hardware-accelerated QOpenGLWidget when running on a GL-capable platform;
# fall back cleanly to QWidget under headless/offscreen test runs.
_USE_OPENGL = os.environ.get("QT_QPA_PLATFORM", "").lower() not in ("offscreen", "minimal")
_USE_OPENGL = _USE_OPENGL and os.environ.get("MIXSIM_DISABLE_OPENGL", "") != "1"
_PlotBase: type[QWidget] = QOpenGLWidget if _USE_OPENGL else QWidget


# Dark-mode palette
BG_DARK = QColor("#12151a")
BG_PANEL = QColor("#1a1f27")
BG_PLOT = QColor("#0e1116")
GRID_COLOR = QColor("#252c38")
GRID_MINOR_COLOR = QColor("#19202b")
GRID_ORIGIN_COLOR = QColor("#5d7698")
AXIS_COLOR = QColor("#6e7b8f")
TEXT_COLOR = QColor("#d9e1ec")
MUTED_TEXT_COLOR = QColor("#8ea0b8")
ACCENT_COLORS = [
    QColor("#4cc9f0"),
    QColor("#f77f00"),
    QColor("#80ed99"),
    QColor("#f72585"),
    QColor("#ffd166"),
    QColor("#b892ff"),
    QColor("#06d6a0"),
    QColor("#ef476f"),
]
LOGIC_COLORS = {
    0: QColor("#4ea8de"),  # Low
    1: QColor("#70e000"),  # High
    2: QColor("#ff595e"),  # X
    3: QColor("#ffca3a"),  # Z
}
CURSOR_A_COLOR = QColor("#ffd166")
CURSOR_B_COLOR = QColor("#ff6b6b")
MARKER_COLOR = QColor("#b892ff")
ZOOM_BOX_COLOR = QColor("#4cc9f0")

BUS_RADIX_CHOICES = (
    ("hex", "Hex (0x3F)"),
    ("dec", "Decimal (Unsigned)"),
    ("signed", "Decimal (Signed)"),
    ("bin", "Binary (0b...)"),
    ("ascii", "ASCII"),
    ("analog_step", "Analog (Step)"),
    ("analog_linear", "Analog (Interpolated)"),
)
ANALOG_STYLE_CHOICES = (
    ("linear", "Interpolated"),
    ("step", "Step"),
)
_BUS_NAME_RE = re.compile(r"^(.+?)(?:\[(\d+)\]|_(\d+))$")
_ZOOM_HISTORY_LIMIT = 60

DARK_STYLESHEET = """
QMainWindow, QWidget, QDialog {
    background-color: #12151a;
    color: #d9e1ec;
    font-family: "Segoe UI", "Arial", sans-serif;
    font-size: 12px;
}
QLabel {
    background-color: transparent;
}
QWidget#transparentContainer {
    background-color: transparent;
}
QDockWidget::title {
    background: #1d232d;
    padding: 5px 8px;
    font-weight: bold;
    border-bottom: 1px solid #2b3444;
}
QToolBar {
    background: #171c24;
    border-bottom: 1px solid #252f3f;
    spacing: 4px;
    padding: 4px 6px;
}
QToolBar::separator {
    background-color: #2c3748;
    width: 1px;
    margin: 4px 6px;
}
QToolBar QLabel {
    color: #9fb0c7;
    font-size: 11px;
    padding: 0px 3px 0px 6px;
}
QToolBar QToolButton {
    background-color: #1f2733;
    border: 1px solid #2f3b4f;
    border-radius: 3px;
    padding: 4px 9px;
    color: #d9e1ec;
}
QToolBar QToolButton:hover {
    background-color: #2b384b;
    border-color: #465a78;
}
QToolBar QToolButton:pressed {
    background-color: #18202b;
}
QToolBar QToolButton:checked {
    background-color: #1e4d70;
    border: 1px solid #4cc9f0;
    color: #ffffff;
    font-weight: 600;
}
QToolBar QToolButton:disabled {
    background-color: #161b22;
    border-color: #222a36;
    color: #546377;
}
QToolBar QToolButton::menu-indicator {
    image: none;
    width: 0px;
}
QTreeWidget, QListWidget, QTableWidget, QLineEdit, QComboBox, QSpinBox, QPlainTextEdit {
    background-color: #171c23;
    border: 1px solid #2b3444;
    border-radius: 3px;
    padding: 3px;
    color: #d9e1ec;
}
QTreeWidget::item {
    min-height: 24px;
    padding: 1px 0px;
}
QTreeWidget::item:selected, QListWidget::item:selected {
    background-color: #274060;
    color: #eef4fb;
}
QHeaderView::section {
    background-color: #1d232d;
    color: #9fb0c7;
    padding: 4px;
    border: 1px solid #2b3444;
}
QPushButton {
    background-color: #243042;
    border: 1px solid #354761;
    border-radius: 3px;
    padding: 4px 10px;
    color: #e6edf7;
}
QPushButton:hover { background-color: #2f4059; }
QPushButton:pressed { background-color: #1b2533; }
QPushButton:checked {
    background-color: #2a5478;
    border-color: #4cc9f0;
    color: #ffffff;
}
QPushButton:disabled {
    background-color: #1a2029;
    border-color: #252d3a;
    color: #5e6d82;
}
QGroupBox {
    border: 1px solid #2b3444;
    border-radius: 4px;
    margin-top: 8px;
    padding-top: 8px;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 8px;
    padding: 0 4px;
    color: #9fb0c7;
}
QTabBar::tab {
    background: #1a1f27;
    padding: 6px 12px;
    border: 1px solid #2b3444;
}
QTabBar::tab:selected {
    background: #243042;
    color: #4cc9f0;
    border-bottom: 2px solid #4cc9f0;
}
QMenu {
    background-color: #1a1f27;
    border: 1px solid #2b3444;
}
QMenu::item:selected {
    background-color: #274060;
}
QToolTip {
    background-color: #1f2733;
    color: #e6edf7;
    border: 1px solid #3d516e;
    padding: 3px 6px;
}
QScrollBar:horizontal {
    background: #141920;
    height: 14px;
    border-top: 1px solid #252f3f;
    margin: 0px;
}
QScrollBar:vertical {
    background: #141920;
    width: 14px;
    border-left: 1px solid #252f3f;
    margin: 0px;
}
QScrollBar::handle:horizontal, QScrollBar::handle:vertical {
    background: #425670;
    border: 1px solid #556f91;
    border-radius: 4px;
    min-width: 28px;
    min-height: 28px;
    margin: 2px;
}
QScrollBar::handle:horizontal:hover, QScrollBar::handle:vertical:hover {
    background: #5b7699;
    border-color: #7ca0c9;
}
QScrollBar::handle:horizontal:disabled, QScrollBar::handle:vertical:disabled {
    background: #1f2630;
    border-color: #283140;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px;
    background: none;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
    background: none;
}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
}
QComboBox#inlineStyle {
    padding: 1px 4px;
    font-size: 11px;
    border: 1px solid #2b3444;
    border-radius: 2px;
    background: #171c23;
}
QComboBox#inlineStyle:hover {
    border-color: #4cc9f0;
}
"""

_SB_STEPS = 10000
_BUS_SHORT_CHOICES = (
    ("hex", "Hex"),
    ("dec", "Dec"),
    ("signed", "Signed"),
    ("bin", "Bin"),
    ("ascii", "ASCII"),
    ("analog_step", "Step"),
    ("analog_linear", "Linear"),
)
_ANALOG_SHORT_CHOICES = (
    ("linear", "Line"),
    ("step", "Step"),
)


# ---------------------------------------------------------------------------
# Data Model & MXSW Loader
# ---------------------------------------------------------------------------

@dataclass
class AnalogTraceData:
    name: str
    is_scale: bool
    is_complex: bool
    real: np.ndarray
    imag: Optional[np.ndarray] = None
    color: QColor = field(default_factory=lambda: QColor("#4cc9f0"))
    visible: bool = True


@dataclass
class DigitalTrackData:
    name: str
    times: np.ndarray
    states: np.ndarray  # uint8: 0=L, 1=H, 2=X, 3=Z
    visible: bool = True


@dataclass
class WaveformData:
    plot_name: str = ""
    analog: list[AnalogTraceData] = field(default_factory=list)
    digital: list[DigitalTrackData] = field(default_factory=list)
    aliases: dict[str, str] = field(default_factory=dict)
    buses: dict[str, list[str]] = field(default_factory=dict)
    user_labels: set[str] = field(default_factory=set)
    analysis_mode: str = ""  # "", "tran", "ac", "dc", "op"

    @property
    def scale(self) -> Optional[AnalogTraceData]:
        for t in self.analog:
            if t.is_scale:
                return t
        return None

    def _resolve_alias(self, name: str) -> str:
        for raw, alias in self.aliases.items():
            if alias == name:
                return raw
        return name

    def find_analog(self, name: str) -> Optional[AnalogTraceData]:
        low = name.lower()
        for t in self.analog:
            if t.name.lower() == low:
                return t
        resolved = self._resolve_alias(name).lower()
        if resolved != low:
            for t in self.analog:
                if t.name.lower() == resolved:
                    return t
        m = re.fullmatch(r"v\((.+)\)", low)
        if m:
            bare = m.group(1).strip()
            for t in self.analog:
                if t.name.lower() == bare:
                    return t
        return None

    def find_digital(self, name: str) -> Optional[DigitalTrackData]:
        for d in self.digital:
            if d.name == name:
                return d
        resolved = self._resolve_alias(name)
        if resolved != name:
            for d in self.digital:
                if d.name == resolved:
                    return d
        return None


@dataclass
class WaveEntry:
    """Display tree entry persisted in .gtkw-style JSON view sessions."""

    kind: str  # "analog", "digital", "bus", "group", "divider"
    name: str
    members: list[str] = field(default_factory=list)  # bus member track names (MSB-first display order)
    custom: bool = False
    reversed: bool = False
    radix: str = "hex"  # bus: hex/dec/signed/bin/ascii/analog_step/analog_linear; analog: linear/step
    color: Optional[str] = None  # "#rrggbb"
    visible: bool = True
    collapsed: bool = False
    children: list[WaveEntry] = field(default_factory=list)

    def to_dict(self) -> dict:
        d: dict = {
            "kind": self.kind,
            "name": self.name,
            "visible": self.visible,
        }
        if self.kind == "bus":
            d.update({
                "members": list(self.members),
                "custom": self.custom,
                "reversed": self.reversed,
                "radix": self.radix,
            })
        elif self.kind == "analog":
            d["radix"] = self.radix
        elif self.kind == "group":
            d["collapsed"] = self.collapsed
            d["children"] = [c.to_dict() for c in self.children]
        if self.color:
            d["color"] = self.color
        return d

    @staticmethod
    def from_dict(d: dict) -> WaveEntry:
        kind = str(d.get("kind", "digital"))
        return WaveEntry(
            kind=kind,
            name=str(d.get("name", "")),
            members=[str(m) for m in d.get("members", [])],
            custom=bool(d.get("custom", False)),
            reversed=bool(d.get("reversed", False)),
            radix=str(d.get("radix", "linear" if kind == "analog" else "hex")),
            color=str(d["color"]) if d.get("color") else None,
            visible=bool(d.get("visible", True)),
            collapsed=bool(d.get("collapsed", False)),
            children=[WaveEntry.from_dict(c) for c in d.get("children", [])],
        )


def load_mxsw(path: str | Path) -> WaveformData:
    """Load binary MXSW WaveformStore file into contiguous numpy arrays."""
    data = Path(path).read_bytes()
    off = 0

    def read_fmt(fmt: str):
        nonlocal off
        sz = struct.calcsize(fmt)
        if off + sz > len(data):
            raise ValueError(f"Truncated MXSW file: {path}")
        vals = struct.unpack_from(fmt, data, off)
        off += sz
        return vals

    def read_str() -> str:
        nonlocal off
        (length,) = read_fmt("<I")
        if off + length > len(data):
            raise ValueError(f"Truncated MXSW string: {path}")
        s = data[off : off + length].decode("utf-8", errors="replace")
        off += length
        return s

    magic = data[off : off + 4]
    off += 4
    if magic != b"MXSW":
        raise ValueError(f"Invalid MXSW magic in {path}")
    (version,) = read_fmt("<I")
    if version != 1:
        raise ValueError(f"Unsupported MXSW version {version}")

    wf = WaveformData(plot_name=read_str())
    n_analog, n_digital = read_fmt("<II")

    color_idx = 0
    for _ in range(n_analog):
        name = read_str()
        (flags,) = read_fmt("<B")
        (count,) = read_fmt("<Q")
        is_scale = bool(flags & 1)
        is_complex = bool(flags & 2)
        nbytes = count * 8
        if off + nbytes > len(data):
            raise ValueError(f"Truncated analog real data for {name}")
        real = np.frombuffer(data, dtype="<f8", count=count, offset=off).copy()
        off += nbytes
        imag = None
        if is_complex:
            if off + nbytes > len(data):
                raise ValueError(f"Truncated analog imag data for {name}")
            imag = np.frombuffer(data, dtype="<f8", count=count, offset=off).copy()
            off += nbytes
        color = ACCENT_COLORS[color_idx % len(ACCENT_COLORS)]
        if not is_scale:
            color_idx += 1
        wf.analog.append(
            AnalogTraceData(
                name=name,
                is_scale=is_scale,
                is_complex=is_complex,
                real=real,
                imag=imag,
                color=color,
                visible=not is_scale,
            )
        )

    event_dtype = np.dtype([("time", "<f8"), ("state", "u1"), ("_pad", "7u1")])
    for _ in range(n_digital):
        name = read_str()
        (count,) = read_fmt("<Q")
        nbytes = count * event_dtype.itemsize
        if off + nbytes > len(data):
            raise ValueError(f"Truncated digital event data for {name}")
        ev = np.frombuffer(data, dtype=event_dtype, count=count, offset=off)
        off += nbytes
        wf.digital.append(
            DigitalTrackData(
                name=name,
                times=ev["time"].copy(),
                states=ev["state"].copy(),
                visible=True,
            )
        )

    meta_path = Path(str(path) + ".meta.json")
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(meta.get("aliases"), dict):
                wf.aliases = {str(k): str(v) for k, v in meta["aliases"].items()}
            if isinstance(meta.get("buses"), dict):
                wf.buses = {str(k): [str(b) for b in v] for k, v in meta["buses"].items() if isinstance(v, list)}
            if isinstance(meta.get("user_labels"), list):
                wf.user_labels = {str(lbl).strip().lower() for lbl in meta["user_labels"] if str(lbl).strip()}
            if isinstance(meta.get("analysis_mode"), str):
                wf.analysis_mode = meta["analysis_mode"].strip().lower()
        except Exception:
            pass

    return wf


def detect_analysis_mode(wf: Optional[WaveformData]) -> str:
    """Detect active simulation mode: 'tran', 'ac', 'dc', or 'op'."""
    if wf is None:
        return "tran"
    if wf.analysis_mode in ("tran", "ac", "dc", "op"):
        return wf.analysis_mode
    pname = (wf.plot_name or "").lower()
    if "operating point" in pname or pname.strip() == "op":
        return "op"
    if "ac " in pname or "ac analysis" in pname or pname.startswith("ac"):
        return "ac"
    if "dc transfer" in pname or "dc sweep" in pname:
        return "dc"
    sc = wf.scale
    if sc is not None:
        sname = sc.name.lower()
        if "freq" in sname:
            return "ac"
        if "sweep" in sname:
            return "dc"
        if "time" in sname:
            return "tran"
        if len(sc.real) <= 1 and wf.analog:
            return "op"
    elif wf.analog:
        max_len = max((len(t.real) for t in wf.analog), default=0)
        if max_len <= 1:
            return "op"
    if any(t.is_complex for t in wf.analog):
        return "ac"
    return "tran"


def x_unit_for_mode(wf: Optional[WaveformData], mode: str) -> str:
    if mode == "ac":
        return "Hz"
    if mode == "dc":
        if wf and wf.scale and wf.scale.name.lower().startswith("i-"):
            return "A"
        return "V"
    if mode == "op":
        return ""
    return "s"


_AUTO_NET_RE = re.compile(r"^(?:n\d+|net_?\d+|_\w+|\d+)$", re.IGNORECASE)


def _strip_spice_wrapper(name: str) -> str:
    s = name.strip()
    low = s.lower()
    if low.startswith(("v(", "i(")) and s.endswith(")"):
        return s[2:-1].strip()
    if low.endswith("#branch"):
        return s
    return s


def _is_user_labeled_entry(entry: WaveEntry, wf: WaveformData) -> bool:
    """Return True if an entry corresponds to a user-labeled net/signal."""
    if not wf.user_labels:
        # Fallback for standalone/older waveforms without explicit user_labels metadata.
        if not wf.aliases:
            return True
        raw = entry.name.strip()
        if raw.lower().endswith("#branch") or raw.startswith("@"):
            return False
        base = _strip_spice_wrapper(raw)
        if _AUTO_NET_RE.match(base) or "." in base:
            return False
        return raw.lower() in {k.lower() for k in wf.aliases} or raw.lower() in {v.lower() for v in wf.aliases.values()}
    candidates = {entry.name.strip().lower(), _strip_spice_wrapper(entry.name).lower()}
    if entry.name in wf.aliases:
        candidates.add(wf.aliases[entry.name].strip().lower())
    for raw, alias in wf.aliases.items():
        if alias.strip().lower() in candidates:
            candidates.add(raw.strip().lower())
            candidates.add(_strip_spice_wrapper(raw).lower())
    return bool(candidates & wf.user_labels)


# ---------------------------------------------------------------------------
# Grid Ticks, Filtering, Buses, Search & Snapping
# ---------------------------------------------------------------------------

def _nice_ticks(lo: float, hi: float, target: int = 8) -> list[float]:
    """Return human-friendly axis tick positions anchored in world coordinates."""
    if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
        return []
    span = hi - lo
    raw = span / max(2, target)
    mag = 10.0 ** math.floor(math.log10(raw))
    step = mag * 10.0
    for mult in (1.0, 2.0, 2.5, 5.0, 10.0):
        if mult * mag >= raw - 1e-18:
            step = mult * mag
            break
    if step <= 0 or not math.isfinite(step):
        return []
    start_k = math.ceil(lo / step - 1e-12)
    end_k = math.floor(hi / step + 1e-12)
    if end_k - start_k > 64:
        return []
    ticks: list[float] = []
    for k in range(start_k, end_k + 1):
        v = k * step
        if abs(v) < step * 1e-9:
            v = 0.0
        ticks.append(v)
    return ticks


def _log_ticks(lo: float, hi: float) -> tuple[list[float], list[float]]:
    """Return (major, minor) world-space ticks for a logarithmic positive X axis."""
    lo_c = max(lo, 1e-30)
    hi_c = max(hi, lo_c * 1.0001)
    p0 = int(math.floor(math.log10(lo_c)))
    p1 = int(math.ceil(math.log10(hi_c)))
    decades = max(1, p1 - p0)
    major: list[float] = []
    minor: list[float] = []
    minor_mults = (2, 3, 4, 5, 6, 7, 8, 9) if decades <= 4 else ((2, 5) if decades <= 7 else ())
    for p in range(p0, p1 + 1):
        base = 10.0 ** p
        if lo_c * (1.0 - 1e-9) <= base <= hi_c * (1.0 + 1e-9):
            major.append(base)
        for m in minor_mults:
            v = m * base
            if lo_c <= v <= hi_c:
                minor.append(v)
    return major, minor


def match_signal_filter(name: str, pattern: str, use_regex: bool = False) -> bool:
    """Match a signal name using substring/wildcard glob (default) or regex."""
    q = pattern.strip()
    if not q:
        return True
    if use_regex:
        try:
            return re.search(q, name, flags=re.IGNORECASE) is not None
        except re.error:
            return False
    ql = q.lower()
    nl = name.lower()
    if any(ch in ql for ch in ("*", "?", "[")):
        return fnmatch.fnmatchcase(nl, ql)
    return ql in nl


def format_bus_value(val: int, width: int, radix: str = "hex") -> str:
    """Format an integer bus value in hex, dec, signed, bin, ascii, or analog."""
    w = max(1, width)
    mask = (1 << w) - 1
    uval = val & mask
    if radix in ("dec", "analog_step", "analog_linear"):
        return str(uval)
    if radix == "signed":
        sign_bit = 1 << (w - 1)
        sval = uval - (1 << w) if (uval & sign_bit) else uval
        return str(sval)
    if radix == "bin":
        return f"0b{uval:0{w}b}"
    if radix == "ascii":
        n_bytes = max(1, (w + 7) // 8)
        chars: list[str] = []
        for shift in range((n_bytes - 1) * 8, -1, -8):
            byte = (uval >> shift) & 0xFF
            chars.append(chr(byte) if 32 <= byte <= 126 else f"\\x{byte:02X}" if n_bytes == 1 else ".")
        return "'" + "".join(chars) + "'"
    hex_digits = max(1, (w + 3) // 4)
    return f"0x{uval:0{hex_digits}X}"


def group_digital_buses(tracks: list[DigitalTrackData]) -> list[tuple[str, list[tuple[int, DigitalTrackData]]]]:
    """Group multi-bit digital tracks matching <name>[<bit>] or <name>_<bit> into buses.

    Returns (bus_name, [(bit_index, track), ...]) sorted MSB-first, only for buses
    with >= 2 member bits.
    """
    groups: dict[str, list[tuple[int, DigitalTrackData]]] = {}
    for tr in tracks:
        if not tr.visible:
            continue
        m = _BUS_NAME_RE.match(tr.name)
        if not m:
            continue
        bname = m.group(1)
        bit = int(m.group(2) if m.group(2) is not None else m.group(3))
        groups.setdefault(bname, []).append((bit, tr))
    buses: list[tuple[str, list[tuple[int, DigitalTrackData]]]] = []
    for bname, members in sorted(groups.items()):
        if len(members) >= 2:
            members.sort(key=lambda pair: pair[0], reverse=True)
            buses.append((bname, members))
    return buses


def digital_state_at(tr: DigitalTrackData, t: float) -> int:
    """Return logic state (0=L, 1=H, 2=X, 3=Z) of a digital track at time t."""
    if len(tr.times) == 0 or t < float(tr.times[0]):
        return 2
    idx = int(np.searchsorted(tr.times, t, side="right")) - 1
    return int(tr.states[max(0, idx)])


def bus_member_pairs(entry: WaveEntry, wf: WaveformData) -> list[tuple[int, DigitalTrackData]]:
    """Resolve a bus WaveEntry into [(bit_weight_index, DigitalTrackData)] pairs."""
    tracks = [wf.find_digital(name) for name in entry.members]
    present = [(name, tr) for name, tr in zip(entry.members, tracks) if tr is not None]
    if not present:
        return []
    # Reversed or custom buses assign positional MSB-first weights (len-1 .. 0).
    if entry.custom or entry.reversed:
        n = len(present)
        return [(n - 1 - i, tr) for i, (_name, tr) in enumerate(present)]
    parsed: list[tuple[int, DigitalTrackData]] = []
    for name, tr in present:
        m = _BUS_NAME_RE.match(name)
        if m is None:
            n = len(present)
            return [(n - 1 - i, p_tr) for i, (_n, p_tr) in enumerate(present)]
        bit = int(m.group(2) if m.group(2) is not None else m.group(3))
        parsed.append((bit, tr))
    return parsed


def bus_int_at(members: list[tuple[int, DigitalTrackData]], t: float) -> tuple[Optional[int], str]:
    """Decode raw integer value or ('X'/'Z') flag at time t."""
    val = 0
    has_x = False
    has_z = False
    for bit, tr in members:
        st = digital_state_at(tr, t)
        if st == 2:
            has_x = True
        elif st == 3:
            has_z = True
        elif st == 1:
            val |= 1 << bit
    if has_x:
        return None, "X"
    if has_z:
        return None, "Z"
    return val, ""


def bus_value_at(members: list[tuple[int, DigitalTrackData]], t: float, radix: str = "hex") -> str:
    """Decode grouped bus value at time t (returns 'X'/'Z' if any bit is unknown/hi-Z)."""
    val, flag = bus_int_at(members, t)
    if val is None:
        return flag
    max_bit = max(b for b, _ in members)
    return format_bus_value(val, max_bit + 1, radix)


def bus_label(entry: WaveEntry, wf: WaveformData) -> str:
    pairs = bus_member_pairs(entry, wf)
    if not pairs:
        return entry.name
    if entry.custom:
        return f"{entry.name}[{len(pairs) - 1}:0]" if not entry.reversed else f"{entry.name}[0:{len(pairs) - 1}]"
    if entry.reversed:
        return f"{entry.name}[0:{len(pairs) - 1}] (rev)"
    return f"{entry.name}[{pairs[0][0]}:{pairs[-1][0]}]"


def _bus_segments(
    members: list[tuple[int, DigitalTrackData]],
    x_min: float,
    x_max: float,
    radix: str,
) -> list[tuple[float, float, str]]:
    """Compute (t0, t1, formatted_label) intervals for a bus over [x_min, x_max]."""
    if not members or x_max <= x_min:
        return []
    ts = np.unique(np.concatenate([tr.times for _, tr in members if len(tr.times) > 0]))
    if len(ts) == 0:
        return []
    edges = ts[(ts > x_min) & (ts < x_max)]
    bounds = [x_min, *[float(e) for e in edges], x_max]
    segs: list[tuple[float, float, str]] = []
    for i in range(len(bounds) - 1):
        t0, t1 = bounds[i], bounds[i + 1]
        if t1 <= t0:
            continue
        lbl = bus_value_at(members, t0 + 1e-18 * (t1 - t0) if i == 0 else t0, radix)
        if segs and segs[-1][2] == lbl:
            segs[-1] = (segs[-1][0], t1, lbl)
        else:
            segs.append((t0, t1, lbl))
    return segs


def _parse_search_value(query: str, width: int) -> tuple[str, Optional[int]]:
    """Parse user value search string (0x3F, 63, -1, 0b1010, 'A', X, Z)."""
    s = query.strip()
    if not s:
        raise ValueError("Enter a value to search for.")
    up = s.upper()
    if up in ("X", "Z"):
        return up, None
    if len(s) == 3 and s[0] == "'" and s[2] == "'":
        return "INT", ord(s[1]) & ((1 << max(1, width)) - 1)
    if s.lower().startswith("0x"):
        return "INT", int(s, 16) & ((1 << max(1, width)) - 1)
    if s.lower().startswith("0b"):
        return "INT", int(s, 2) & ((1 << max(1, width)) - 1)
    if re.fullmatch(r"[+-]?\d+", s):
        return "INT", int(s, 10) & ((1 << max(1, width)) - 1)
    if re.fullmatch(r"[0-9a-fA-F]+", s):
        return "INT", int(s, 16) & ((1 << max(1, width)) - 1)
    raise ValueError(f"Unrecognized value: {query!r} (try 0x3F, 63, 0b1010, 'A', X, or Z)")


def find_edge_time(
    entry: WaveEntry,
    wf: WaveformData,
    t_from: float,
    direction: str = "next",
    edge: str = "any",
    threshold: Optional[float] = None,
) -> Optional[float]:
    """Find next/previous edge timestamp on a digital bit, bus, or analog trace."""
    forward = direction == "next"
    eps = 1e-18 * max(1.0, abs(t_from))

    if entry.kind == "digital":
        tr = wf.find_digital(entry.name)
        if tr is None or len(tr.times) < 2:
            return None
        cand: list[float] = []
        for i in range(1, len(tr.times)):
            prev_s, cur_s = int(tr.states[i - 1]), int(tr.states[i])
            if prev_s == cur_s:
                continue
            if edge == "rising" and not (prev_s == 0 and cur_s == 1):
                continue
            if edge == "falling" and not (prev_s == 1 and cur_s == 0):
                continue
            cand.append(float(tr.times[i]))
        if forward:
            return next((t for t in cand if t > t_from + eps), None)
        return next((t for t in reversed(cand) if t < t_from - eps), None)

    if entry.kind == "bus":
        pairs = bus_member_pairs(entry, wf)
        if not pairs:
            return None
        ts = np.unique(np.concatenate([tr.times for _, tr in pairs if len(tr.times) > 0]))
        if len(ts) < 2:
            return None
        cand = []
        prev_v, prev_f = bus_int_at(pairs, float(ts[0]))
        for t in ts[1:]:
            tf = float(t)
            cur_v, cur_f = bus_int_at(pairs, tf)
            if (cur_v, cur_f) == (prev_v, prev_f):
                continue
            if edge == "any":
                cand.append(tf)
            elif cur_v is not None and prev_v is not None:
                if edge == "rising" and cur_v > prev_v:
                    cand.append(tf)
                elif edge == "falling" and cur_v < prev_v:
                    cand.append(tf)
            prev_v, prev_f = cur_v, cur_f
        if forward:
            return next((t for t in cand if t > t_from + eps), None)
        return next((t for t in reversed(cand) if t < t_from - eps), None)

    if entry.kind == "analog" and wf.scale is not None:
        tr = wf.find_analog(entry.name)
        if tr is None or len(tr.real) < 2 or len(tr.real) != len(wf.scale.real):
            return None
        sx = wf.scale.real
        ys = tr.real
        th = float(0.5 * (np.nanmin(ys) + np.nanmax(ys))) if threshold is None else threshold
        above = ys >= th
        cross_idx = np.flatnonzero(above[1:] != above[:-1]) + 1
        cand_t: list[float] = []
        for idx in cross_idx:
            rising = bool(above[idx]) and not bool(above[idx - 1])
            if edge == "rising" and not rising:
                continue
            if edge == "falling" and rising:
                continue
            y0, y1 = float(ys[idx - 1]), float(ys[idx])
            frac = (th - y0) / (y1 - y0) if abs(y1 - y0) > 1e-30 else 0.5
            cand_t.append(float(sx[idx - 1] + frac * (sx[idx] - sx[idx - 1])))
        if forward:
            return next((t for t in cand_t if t > t_from + eps), None)
        return next((t for t in reversed(cand_t) if t < t_from - eps), None)
    return None


def find_bus_value_time(
    entry: WaveEntry,
    wf: WaveformData,
    query: str,
    t_from: float,
    direction: str = "next",
) -> Optional[float]:
    """Find next/previous timestamp where a bus or digital bit equals query."""
    forward = direction == "next"
    eps = 1e-18 * max(1.0, abs(t_from))

    if entry.kind == "digital":
        tr = wf.find_digital(entry.name)
        if tr is None or len(tr.times) == 0:
            return None
        mode, target_val = _parse_search_value(query, 1)
        target_state = {"X": 2, "Z": 3}.get(mode, 1 if target_val else 0)
        cand = [
            float(tr.times[i])
            for i in range(len(tr.times))
            if int(tr.states[i]) == target_state and (i == 0 or int(tr.states[i - 1]) != target_state)
        ]
        if forward:
            return next((t for t in cand if t > t_from + eps), None)
        return next((t for t in reversed(cand) if t < t_from - eps), None)

    if entry.kind != "bus":
        raise ValueError("Value search works on digital signals and buses.")
    pairs = bus_member_pairs(entry, wf)
    if not pairs:
        return None
    width = max(b for b, _ in pairs) + 1
    mode, target_val = _parse_search_value(query, width)
    mask = (1 << width) - 1
    ts = np.unique(np.concatenate([tr.times for _, tr in pairs if len(tr.times) > 0]))
    if len(ts) == 0:
        return None
    matches: list[float] = []
    prev_key = None
    for t in ts:
        tf = float(t)
        val, flag = bus_int_at(pairs, tf)
        cur_key = (flag if val is None else (val & mask))
        if cur_key == prev_key:
            continue
        prev_key = cur_key
        if (mode in ("X", "Z") and flag == mode) or (mode == "INT" and val is not None and (val & mask) == target_val):
            matches.append(tf)
    if forward:
        return next((t for t in matches if t > t_from + eps), None)
    return next((t for t in reversed(matches) if t < t_from - eps), None)


def snap_time_to_edge(
    t: float,
    tracks: list[DigitalTrackData],
    x_min: float,
    x_max: float,
    px_width: float,
    log_x: bool = False,
    px_tol: float = 12.0,
) -> float:
    """Snap time t to the nearest visible digital transition within px_tol pixels."""
    if not tracks or px_width <= 1.0 or x_max <= x_min:
        return t
    tx0 = math.log10(max(x_min, 1e-30)) if log_x else x_min
    tx1 = math.log10(max(x_max, 1e-30)) if log_x else x_max
    t_tx = math.log10(max(t, 1e-30)) if log_x else t
    tx_tol = (px_tol / px_width) * (tx1 - tx0)

    best_t = t
    best_d = tx_tol
    for tr in tracks:
        if len(tr.times) == 0:
            continue
        idx = int(np.searchsorted(tr.times, t))
        for j in (idx - 1, idx):
            if 0 <= j < len(tr.times):
                cand = float(tr.times[j])
                if cand < x_min or cand > x_max:
                    continue
                cand_tx = math.log10(max(cand, 1e-30)) if log_x else cand
                d = abs(cand_tx - t_tx)
                if d <= best_d:
                    best_d = d
                    best_t = cand
    return best_t


# ---------------------------------------------------------------------------
# Decimation, FFT & Waveform Math
# ---------------------------------------------------------------------------

def _decimate_spectrum_max(
    freqs: np.ndarray,
    vals: np.ndarray,
    max_buckets: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Peak-preserving max decimation so narrow harmonic spikes are never lost."""
    n = min(len(freqs), len(vals))
    if n <= max_buckets or max_buckets <= 0:
        return freqs[:n], vals[:n]
    edges = np.linspace(0, n, max_buckets + 1, dtype=np.int64)
    starts = edges[:-1]
    ends = np.maximum(starts + 1, edges[1:])
    out_f = np.empty(max_buckets, dtype=np.float64)
    out_v = np.empty(max_buckets, dtype=np.float64)
    for i in range(max_buckets):
        sl = vals[starts[i] : ends[i]]
        k = int(np.argmax(sl))
        out_f[i] = freqs[starts[i] + k]
        out_v[i] = sl[k]
    return out_f, out_v


def decimate_minmax_np(
    x: np.ndarray,
    y: np.ndarray,
    x_start: float,
    x_end: float,
    max_buckets: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized min-max envelope decimation for smooth 60 FPS pan/zoom."""
    n = min(len(x), len(y))
    if n == 0 or max_buckets <= 0 or x_end <= x_start:
        return np.empty(0), np.empty(0)

    i0 = max(0, int(np.searchsorted(x[:n], x_start, side="left")) - 1)
    i1 = min(n, int(np.searchsorted(x[:n], x_end, side="right")) + 1)
    xs = x[i0:i1]
    ys = y[i0:i1]
    count = len(xs)
    if count <= max_buckets * 2:
        return xs, ys

    # Fast O(N) C-level block min/max when sample spacing is nearly uniform (~2-3 ms for 2M pts).
    stride = count // max_buckets
    if stride >= 2 and count >= 64:
        step = max(1, count // 64)
        idx = np.arange(0, count, step)
        if len(idx) >= 3:
            frac_x = (xs[idx] - xs[0]) / max(1e-30, float(xs[-1] - xs[0]))
            expected = idx / float(count - 1)
            if float(np.max(np.abs(frac_x - expected))) < 0.02:
                # Partition 100% of samples evenly across max_buckets (no collapsed tail gap).
                idx_b = np.arange(max_buckets, dtype=np.int64)
                starts = (idx_b * count) // max_buckets
                ends = ((idx_b + 1) * count) // max_buckets
                min_vals = np.minimum.reduceat(ys, starts)
                max_vals = np.maximum.reduceat(ys, starts)
                x_rep = 0.5 * (xs[starts] + xs[np.maximum(starts, ends - 1)])
                out_x = np.empty(max_buckets * 2, dtype=np.float64)
                out_y = np.empty(max_buckets * 2, dtype=np.float64)
                out_x[0::2] = x_rep
                out_x[1::2] = x_rep
                out_y[0::2] = min_vals
                out_y[1::2] = max_vals
                return out_x, out_y

    span = x_end - x_start
    buckets = np.clip(
        ((xs - x_start) * (max_buckets / span)).astype(np.int64),
        0,
        max_buckets - 1,
    )
    change = np.empty(count, dtype=bool)
    change[0] = True
    change[1:] = buckets[1:] != buckets[:-1]
    starts = np.flatnonzero(change)
    ends = np.empty_like(starts)
    ends[:-1] = starts[1:]
    ends[-1] = count

    min_vals = np.minimum.reduceat(ys, starts)
    max_vals = np.maximum.reduceat(ys, starts)
    x_rep = 0.5 * (xs[starts] + xs[np.maximum(starts, ends - 1)])

    out_x = np.empty(len(starts) * 2, dtype=np.float64)
    out_y = np.empty(len(starts) * 2, dtype=np.float64)
    out_x[0::2] = x_rep
    out_x[1::2] = x_rep
    out_y[0::2] = min_vals
    out_y[1::2] = max_vals
    return out_x, out_y


def format_eng(val: float, unit: str = "") -> str:
    if not math.isfinite(val):
        return str(val)
    if val == 0.0:
        return f"0{unit}"
    prefixes = [
        (1e9, "G"),
        (1e6, "M"),
        (1e3, "k"),
        (1.0, ""),
        (1e-3, "m"),
        (1e-6, "u"),
        (1e-9, "n"),
        (1e-12, "p"),
        (1e-15, "f"),
    ]
    av = abs(val)
    for scale, p in prefixes:
        if av >= scale:
            return f"{val / scale:.4g}{p}{unit}"
    return f"{val:.4e}{unit}"


def compute_fft_np(
    time: np.ndarray,
    signal: np.ndarray,
    hann: bool = True,
    max_harmonic: int = 10,
) -> tuple[np.ndarray, np.ndarray, float, float]:
    """Compute magnitude spectrum, fundamental peak (Hz), and THD (%) via numpy FFT."""
    if len(time) < 8 or len(signal) != len(time):
        return np.empty(0), np.empty(0), 0.0, 0.0
    span = float(time[-1] - time[0])
    if span <= 0.0:
        return np.empty(0), np.empty(0), 0.0, 0.0

    n = 1 << int(math.floor(math.log2(len(signal))))
    n = max(8, min(n, 1 << 18))
    dt = np.diff(time)
    uniform = len(dt) > 0 and np.all(np.abs(dt - dt[0]) <= abs(dt[0]) * 1e-6)
    if uniform and len(signal) >= n:
        y = signal[:n].astype(np.float64)
        fs = 1.0 / float(dt[0])
    else:
        tg = np.linspace(float(time[0]), float(time[-1]), n, endpoint=False)
        y = np.interp(tg, time, signal)
        fs = n / span

    w = np.hanning(n) if hann else np.ones(n)
    win_sum = float(np.sum(w))
    spec = np.fft.rfft(y * w)
    mag = np.abs(spec) * (2.0 / win_sum)
    mag[0] *= 0.5
    if n % 2 == 0:
        mag[-1] *= 0.5
    freqs = np.fft.rfftfreq(n, d=1.0 / fs)
    if len(mag) < 4:
        return freqs, mag, 0.0, 0.0

    k1 = int(np.argmax(mag[1:-1])) + 1
    df = fs / n
    f0 = float(freqs[k1])
    if 1 < k1 < len(mag) - 2:
        yl = math.log(max(float(mag[k1 - 1]), 1e-30))
        yc = math.log(max(float(mag[k1]), 1e-30))
        yr = math.log(max(float(mag[k1 + 1]), 1e-30))
        denom = yl - 2.0 * yc + yr
        if abs(denom) > 1e-18:
            delta = max(-0.5, min(0.5, 0.5 * (yl - yr) / denom))
            f0 = (k1 + delta) * df

    radius = 2 if hann else 0
    corr = (2.0 / 3.0) if hann else 1.0

    def band_pwr(freq_hz: float) -> float:
        c = int(round(freq_hz / df))
        if c <= 0 or c >= len(mag) - 1:
            return 0.0
        lo = max(1, c - radius)
        hi = min(len(mag) - 1, c + radius + 1)
        return float(np.sum(mag[lo:hi] ** 2)) * corr

    p1 = band_pwr(f0)
    ph = 0.0
    for h in range(2, max_harmonic + 1):
        fh = f0 * h
        if fh >= fs * 0.5:
            break
        ph += band_pwr(fh)
    thd = 100.0 * math.sqrt(ph / p1) if p1 > 0.0 else 0.0
    return freqs, mag, f0, thd


def _trapezoid(y: np.ndarray, x: np.ndarray) -> float:
    return float(np.trapezoid(y, x)) if hasattr(np, "trapezoid") else float(np.trapz(y, x))


_SAFE_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
}
_SAFE_UNARYOPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _safe_eval_ast(node: ast.AST, env: dict[str, object]):
    if isinstance(node, ast.Expression):
        return _safe_eval_ast(node.body, env)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, complex)):
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in env or callable(env[node.id]):
            raise ValueError(f"Unknown identifier: {node.id}")
        return env[node.id]
    if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_UNARYOPS:
        return _SAFE_UNARYOPS[type(node.op)](_safe_eval_ast(node.operand, env))
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_BINOPS:
        return _SAFE_BINOPS[type(node.op)](
            _safe_eval_ast(node.left, env), _safe_eval_ast(node.right, env)
        )
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.keywords:
            raise ValueError("Keyword arguments are not supported in expressions")
        fn = env.get(node.func.id)
        if not callable(fn):
            raise ValueError(f"Unknown function: {node.func.id}")
        args = [_safe_eval_ast(a, env) for a in node.args]
        return fn(*args)
    raise ValueError(f"Unsupported expression syntax: {type(node).__name__}")


def eval_math_expr(expr: str, wf: WaveformData) -> tuple[bool, float | np.ndarray]:
    """Evaluate waveform math expression against loaded WaveformData safely via AST.

    Preserves complex values (real + 1j*imag) for .ac sweeps so expressions like
    ``dB20(abs(V(out)))`` and ``phase(V(out))`` produce exact Bode curves.
    """
    scale = wf.scale
    if scale is None:
        raise ValueError("No scale vector loaded")
    t = scale.real

    def _trapezoid_any(v: np.ndarray) -> float:
        return _trapezoid(v, t)

    env: dict[str, object] = {
        "pi": math.pi,
        "abs": np.abs,
        "mag": np.abs,
        "real": np.real,
        "imag": np.imag,
        "phase": lambda v: np.degrees(np.angle(v)),
        "arg": lambda v: np.degrees(np.angle(v)),
        "sqrt": np.sqrt,
        "log10": np.log10,
        "ln": np.log,
        "log": np.log,
        "sin": np.sin,
        "cos": np.cos,
        "tan": np.tan,
        "dB20": lambda v: 20.0 * np.log10(np.maximum(np.abs(v), 1e-15)),
        "db20": lambda v: 20.0 * np.log10(np.maximum(np.abs(v), 1e-15)),
        "rms": lambda v: (
            math.sqrt(max(0.0, _trapezoid_any(np.abs(v) ** 2) / (t[-1] - t[0])))
            if isinstance(v, np.ndarray) and len(v) > 1 and t[-1] > t[0]
            else abs(float(np.abs(v)))
        ),
        "avg": lambda v: (
            _trapezoid_any(np.real(v)) / (t[-1] - t[0])
            if isinstance(v, np.ndarray) and len(v) > 1 and t[-1] > t[0]
            else float(np.real(v))
        ),
        "mean": lambda v: float(np.mean(np.real(v))),
        "min": lambda v: float(np.min(np.real(v))),
        "max": lambda v: float(np.max(np.real(v))),
        "thd": lambda v: compute_fft_np(t, np.real(v))[3] if isinstance(v, np.ndarray) else 0.0,
        "freq": lambda v: compute_fft_np(t, np.real(v))[2] if isinstance(v, np.ndarray) else 0.0,
    }

    refs: dict[str, str] = {}

    def sub_ref(m: re.Match[str]) -> str:
        key = m.group(0)
        tr = wf.find_analog(key)
        if tr is None:
            raise ValueError(f"Unknown trace: {key}")
        var = f"__tr_{len(refs)}"
        env[var] = (tr.real + 1j * tr.imag) if (tr.is_complex and tr.imag is not None) else tr.real
        refs[key] = var
        return var

    _si_scales = {
        "meg": "1e6", "g": "1e9", "k": "1e3", "m": "1e-3",
        "u": "1e-6", "n": "1e-9", "p": "1e-12", "f": "1e-15",
    }

    def sub_si(m: re.Match[str]) -> str:
        num, suf = m.group(1), m.group(2)
        sc = _si_scales.get(suf.lower())
        return f"({num}*{sc})" if sc else m.group(0)

    py_expr = re.sub(r"\b[VvIi]\([^)]+\)", sub_ref, expr)
    py_expr = re.sub(
        r"(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)(meg|[gkmunpf])(?![A-Za-z0-9_])",
        sub_si,
        py_expr,
        flags=re.IGNORECASE,
    )
    py_expr = py_expr.replace("^", "**")
    try:
        tree = ast.parse(py_expr, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Invalid expression syntax: {exc.msg}") from None
    res = _safe_eval_ast(tree, env)
    if isinstance(res, np.ndarray):
        return False, np.asarray(res)
    return True, float(np.real(res))


def _iter_leaves(entries: list[WaveEntry]):
    for e in entries:
        if e.kind == "group":
            yield from _iter_leaves(e.children)
        else:
            yield e


def _build_default_entries(
    wf: WaveformData,
    group_buses: bool = True,
    split_buses: Optional[set[str]] = None,
    default_radix: str = "hex",
    group_labeled_first: bool = True,
) -> list[WaveEntry]:
    """Build display entries with auto-grouped buses and dotted/slashed hierarchy."""
    split = split_buses or set()
    flat_items: list[WaveEntry] = []

    for t in wf.analog:
        if t.is_scale:
            continue
        flat_items.append(WaveEntry(
            kind="analog",
            name=t.name,
            radix="linear",
            color=t.color.name(),
            visible=t.visible,
        ))

    used_dig: set[str] = set()
    if group_buses:
        all_dig_vis = [DigitalTrackData(d.name, d.times, d.states, True) for d in wf.digital]
        for bname, members in group_digital_buses(all_dig_vis):
            if bname in split:
                continue
            member_names = [tr.name for _, tr in members]
            vis = any(wf.find_digital(n).visible for n in member_names if wf.find_digital(n))
            flat_items.append(WaveEntry(
                kind="bus",
                name=bname,
                members=member_names,
                custom=False,
                reversed=False,
                radix=default_radix,
                visible=vis,
            ))
            used_dig.update(member_names)

    for d in wf.digital:
        if d.name in used_dig:
            continue
        flat_items.append(WaveEntry(
            kind="digital",
            name=d.name,
            visible=d.visible,
        ))

    # Separate user-labeled signals (shown first) from unlabeled/internal signals ('Others').
    labeled_items: list[WaveEntry] = []
    other_items: list[WaveEntry] = []
    use_split = group_labeled_first and (bool(wf.user_labels) or bool(wf.aliases))
    for entry in flat_items:
        if not use_split or _is_user_labeled_entry(entry, wf):
            labeled_items.append(entry)
        else:
            other_items.append(entry)

    def _group_hier(items: list[WaveEntry]) -> list[WaveEntry]:
        out: list[WaveEntry] = []
        hier_groups: dict[str, WaveEntry] = {}

        def _split_scope(name: str) -> Optional[str]:
            clean = name.strip()
            if clean.lower().startswith(("v(", "i(")) and clean.endswith(")"):
                clean = clean[2:-1]
            for sep in (".", "/"):
                if sep in clean:
                    scope = clean.rsplit(sep, 1)[0].strip()
                    if scope:
                        return scope
            return None

        for entry in items:
            scope = _split_scope(entry.name)
            if scope is None:
                out.append(entry)
                continue
            grp = hier_groups.get(scope)
            if grp is None:
                grp = WaveEntry(kind="group", name=scope, collapsed=False, visible=True)
                hier_groups[scope] = grp
                out.append(grp)
            grp.children.append(entry)
        return out

    root_entries = _group_hier(labeled_items)
    if other_items:
        others_grp = WaveEntry(
            kind="group",
            name="Others",
            collapsed=bool(labeled_items),
            visible=True,
            children=_group_hier(other_items),
        )
        root_entries.append(others_grp)
    return root_entries


# ---------------------------------------------------------------------------
# Custom Signal Tree with Safe Drag-and-Drop Reordering
# ---------------------------------------------------------------------------

class SignalTreeWidget(QTreeWidget):
    """Drag-and-drop signal hierarchy supporting groups, dividers, and multi-select."""

    structure_changed = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setHeaderLabels(["Signal", "Style", "Color"])
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setIndentation(14)
        self.setRootIsDecorated(True)
        hdr = self.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.setColumnWidth(1, 84)
        self.setColumnWidth(2, 44)

    def dropEvent(self, event) -> None:  # noqa: N802
        super().dropEvent(event)
        self.structure_changed.emit()


# ---------------------------------------------------------------------------
# Waveform Canvas
# ---------------------------------------------------------------------------

class WaveformCanvas(_PlotBase):
    """Stacked Analog + Digital waveform canvas with moving grid, box zoom, and interactive point/line markers."""

    markers_changed = pyqtSignal()
    view_changed = pyqtSignal()
    hover_changed = pyqtSignal(str)
    highlight_changed = pyqtSignal(object)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(480, 320)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.wf: Optional[WaveformData] = None
        self.entries: list[WaveEntry] = []
        self._entries_wf: Optional[WaveformData] = None
        self.prefs: MixSimPreferences = load_preferences()

        self.x_min = 0.0
        self.x_max = 1.0
        self.y_min = -1.0
        self.y_max = 1.0
        self.analysis_mode = "tran"
        self.snap_markers = self.prefs.snap_to_edges
        self.show_marker_labels = self.prefs.show_marker_labels
        self.bus_radix = self.prefs.default_bus_radix
        self.group_buses = True
        self.log_x = False
        self.ac_mode = self.prefs.default_ac_mode  # "mag_db", "phase", or "real"
        self.x_unit = "s"
        self.drag_mode = "box_zoom"  # "box_zoom" | "pan" | "point_marker" | "h_line" | "v_line"

        # New interactive markers placed/dragged directly with the mouse.
        self.point_markers: list[dict] = []  # {id, label, trace, x, y, color, note}
        self.line_markers: list[dict] = []   # {id, orientation: 'v'|'h', value, label, color, note}
        self.selected_marker_id: Optional[str] = None
        self._next_pt_idx = 1
        self._next_v_idx = 1
        self._next_h_idx = 1

        self._zoom_undo: list[tuple[float, float, float, float]] = []
        self._zoom_redo: list[tuple[float, float, float, float]] = []
        self._dragging: Optional[str] = None  # "pan" | "box_zoom" | "pt:<id>" | "ln:<id>"
        self._last_pos = QPointF()
        self._box_start = QPointF()
        self._box_end = QPointF()
        self._wheel_pushed = False
        self.highlighted_entry: Optional[WaveEntry] = None
        self._legend_hits: list[tuple[QRectF, WaveEntry]] = []

    def set_highlighted_entry(self, entry: Optional[WaveEntry], emit: bool = False) -> None:
        if entry is self.highlighted_entry:
            return
        self.highlighted_entry = entry
        if emit:
            self.highlight_changed.emit(entry)
        self.update()

    def _has_active_highlight(
        self,
        vis_analog: list[tuple[WaveEntry, AnalogTraceData]],
        dig_rows: list[tuple[str, object]],
    ) -> bool:
        hl = self.highlighted_entry
        if hl is None:
            return False
        if any(e is hl for e, _ in vis_analog):
            return True
        for kind, payload in dig_rows:
            if kind == "bus" and payload[2] is hl:
                return True
            if kind == "bit" and payload[1] is hl:
                return True
        return False

    def set_entries(self, entries: list[WaveEntry], wf: Optional[WaveformData] = None) -> None:
        self.entries = entries
        if wf is not None:
            self._entries_wf = wf
        self.update()

    def set_waveform(self, wf: WaveformData, keep_view: bool = False) -> None:
        self.wf = wf
        if self._entries_wf is not wf:
            self.entries = _build_default_entries(
                wf,
                self.group_buses,
                default_radix=self.bus_radix,
                group_labeled_first=self.prefs.group_labeled_first,
            )
            self._entries_wf = wf
        self.analysis_mode = detect_analysis_mode(wf)
        self.x_unit = x_unit_for_mode(wf, self.analysis_mode)
        is_freq = self.analysis_mode == "ac"
        if not keep_view:
            self.log_x = is_freq
            self._zoom_undo.clear()
            self._zoom_redo.clear()
            self.fit_all(record_history=False)
        else:
            self.update()
            self.markers_changed.emit()

    def _y_unit(self) -> str:
        if self.analysis_mode == "ac":
            return "dB" if self.ac_mode == "mag_db" else ("°" if self.ac_mode == "phase" else "")
        return ""

    def _px_to_y(self, py: float, rect: QRectF) -> float:
        return self.y_min + (rect.bottom() - py) / max(1.0, rect.height()) * (self.y_max - self.y_min)

    def _snap_point_to_trace(self, x: float, py: float, a_rect: QRectF) -> tuple[Optional[str], float, float]:
        """Return (trace_name_or_None, snapped_x, snapped_y) snapping to closest visible analog trace."""
        if not self.wf or not self.wf.scale or len(self.wf.scale.real) == 0:
            return None, x, self._px_to_y(py, a_rect)
        sx = self.wf.scale.real
        x_clamped = max(float(sx[0]), min(float(sx[-1]), x))
        best_name: Optional[str] = None
        best_y = self._px_to_y(py, a_rect)
        best_dist = 24.0  # px snap tolerance
        for _entry, tr in self._visible_analog_entries():
            if len(tr.real) != len(sx):
                continue
            ys = self._trace_y(tr)
            vy = float(np.interp(x_clamped, sx, ys))
            vpy = self._y_to_px(vy, a_rect)
            d = abs(vpy - py)
            if d < best_dist:
                best_dist = d
                best_name = tr.name
                best_y = vy
        return best_name, (x_clamped if best_name else x), best_y

    def add_point_marker(self, x: float, y: float, trace: Optional[str] = None, note: str = "") -> dict:
        mid = f"pt_{self._next_pt_idx}"
        label = f"P{self._next_pt_idx}"
        self._next_pt_idx += 1
        color = MARKER_COLOR.name()
        if trace and self.wf:
            tr = self.wf.find_analog(trace)
            if tr is not None:
                color = tr.color.name()
        m = {"id": mid, "label": label, "trace": trace or "", "x": float(x), "y": float(y), "color": color, "note": note}
        self.point_markers.append(m)
        self.selected_marker_id = mid
        self.markers_changed.emit()
        self.update()
        return m

    def add_line_marker(self, orientation: str, value: float, note: str = "") -> dict:
        if orientation == "h":
            mid = f"h_{self._next_h_idx}"
            label = f"H{self._next_h_idx}"
            self._next_h_idx += 1
            color = CURSOR_B_COLOR.name()
        else:
            orientation = "v"
            mid = f"v_{self._next_v_idx}"
            label = f"V{self._next_v_idx}"
            self._next_v_idx += 1
            color = CURSOR_A_COLOR.name()
        m = {"id": mid, "orientation": orientation, "value": float(value), "label": label, "color": color, "note": note}
        self.line_markers.append(m)
        self.selected_marker_id = mid
        self.markers_changed.emit()
        self.update()
        return m

    def find_marker(self, marker_id: Optional[str]) -> tuple[Optional[str], Optional[dict]]:
        if not marker_id:
            return None, None
        for m in self.point_markers:
            if m["id"] == marker_id:
                return "point", m
        for m in self.line_markers:
            if m["id"] == marker_id:
                return "line", m
        return None, None

    def delete_marker(self, marker_id: str) -> bool:
        before = len(self.point_markers) + len(self.line_markers)
        self.point_markers = [m for m in self.point_markers if m["id"] != marker_id]
        self.line_markers = [m for m in self.line_markers if m["id"] != marker_id]
        changed = (len(self.point_markers) + len(self.line_markers)) != before
        if changed:
            if self.selected_marker_id == marker_id:
                self.selected_marker_id = None
            self.markers_changed.emit()
            self.update()
        return changed

    def clear_markers(self) -> None:
        self.point_markers.clear()
        self.line_markers.clear()
        self.selected_marker_id = None
        self.markers_changed.emit()
        self.update()

    def _hit_marker(self, pos: QPointF, a_rect: QRectF, d_rect: QRectF) -> Optional[str]:
        bottom = d_rect.bottom() if d_rect.height() > 0 else a_rect.bottom()
        # Check point markers first (higher precision targets).
        for m in reversed(self.point_markers):
            px = self._x_to_px(m["x"], a_rect)
            py = self._y_to_px(m["y"], a_rect)
            if math.hypot(pos.x() - px, pos.y() - py) <= 10.0:
                return m["id"]
        # Check line markers.
        for m in reversed(self.line_markers):
            if m["orientation"] == "v":
                px = self._x_to_px(m["value"], a_rect)
                if a_rect.top() - 18 <= pos.y() <= bottom and abs(pos.x() - px) <= 6.0:
                    return m["id"]
            else:
                py = self._y_to_px(m["value"], a_rect)
                if a_rect.left() <= pos.x() <= a_rect.right() + 60 and abs(pos.y() - py) <= 6.0:
                    return m["id"]
        return None

    def _view_state(self) -> tuple[float, float, float, float]:
        return (self.x_min, self.x_max, self.y_min, self.y_max)

    def _apply_view_state(self, state: tuple[float, float, float, float]) -> None:
        self.x_min, self.x_max, self.y_min, self.y_max = state
        self.view_changed.emit()
        self.update()

    def _push_zoom_state(self) -> None:
        cur = self._view_state()
        if self._zoom_undo and self._zoom_undo[-1] == cur:
            return
        self._zoom_undo.append(cur)
        if len(self._zoom_undo) > _ZOOM_HISTORY_LIMIT:
            del self._zoom_undo[0]
        self._zoom_redo.clear()

    def can_zoom_undo(self) -> bool:
        return bool(self._zoom_undo)

    def can_zoom_redo(self) -> bool:
        return bool(self._zoom_redo)

    def zoom_undo(self) -> None:
        if not self._zoom_undo:
            return
        self._zoom_redo.append(self._view_state())
        self._apply_view_state(self._zoom_undo.pop())

    def zoom_redo(self) -> None:
        if not self._zoom_redo:
            return
        self._zoom_undo.append(self._view_state())
        self._apply_view_state(self._zoom_redo.pop())

    def center_on_time(self, t: float) -> None:
        if self.x_min <= t <= self.x_max:
            self.update()
            return
        self._push_zoom_state()
        tx0, tx1 = self._tx(self.x_min), self._tx(self.x_max)
        half = 0.5 * (tx1 - tx0)
        tc = self._tx(t)
        self.x_min = self._inv_tx(tc - half)
        self.x_max = self._inv_tx(tc + half)
        self.view_changed.emit()
        self.update()

    def _trace_y(self, t: AnalogTraceData) -> np.ndarray:
        if t.is_complex and t.imag is not None:
            if self.ac_mode == "mag_db":
                return 20.0 * np.log10(np.maximum(np.hypot(t.real, t.imag), 1e-15))
            if self.ac_mode == "phase":
                return np.degrees(np.arctan2(t.imag, t.real))
        return t.real

    def _scale_x_arr(self, arr: np.ndarray) -> np.ndarray:
        return np.log10(np.maximum(arr, 1e-30)) if self.log_x else arr

    def _tx(self, x: float) -> float:
        return math.log10(max(x, 1e-30)) if self.log_x else x

    def _inv_tx(self, tx: float) -> float:
        return 10.0 ** tx if self.log_x else tx

    def fit_all(self, record_history: bool = True) -> None:
        if not self.wf or not self.wf.scale or len(self.wf.scale.real) == 0:
            self.update()
            return
        if record_history:
            self._push_zoom_state()
        sx = self.wf.scale.real
        if self.log_x:
            pos = sx[sx > 0]
            self.x_min = float(pos[0]) if len(pos) else 1.0
        else:
            self.x_min = float(sx[0])
        self.x_max = float(sx[-1])
        if self.x_max <= self.x_min:
            self.x_max = self.x_min * 10.0 if self.log_x else self.x_min + 1.0
        self._fit_y()
        self.markers_changed.emit()
        self.view_changed.emit()
        self.update()

    def _fit_y(self) -> None:
        if not self.wf:
            return
        lo, hi = self._analog_data_y_bounds()
        self.y_min = lo
        self.y_max = hi
        self.view_changed.emit()

    def _analog_data_y_bounds(self) -> tuple[float, float]:
        if not self.wf:
            return -1.0, 1.0
        lo, hi = math.inf, -math.inf
        for _entry, t in self._visible_analog_entries():
            if len(t.real) == 0:
                continue
            ys = self._trace_y(t)
            lo = min(lo, float(np.nanmin(ys)))
            hi = max(hi, float(np.nanmax(ys)))
        if not math.isfinite(lo) or not math.isfinite(hi):
            lo, hi = -1.0, 1.0
        if hi <= lo:
            lo -= 0.5
            hi += 0.5
        pad = 0.08 * (hi - lo)
        return lo - pad, hi + pad

    def full_bounds(self) -> tuple[float, float, float, float]:
        """Return (tx_min, tx_max, y_min, y_max) covering the full loaded dataset."""
        if not self.wf or not self.wf.scale or len(self.wf.scale.real) == 0:
            return self._tx(self.x_min), self._tx(self.x_max), self.y_min, self.y_max
        sx = self.wf.scale.real
        if self.log_x:
            pos = sx[sx > 0]
            fx0 = float(pos[0]) if len(pos) else 1.0
        else:
            fx0 = float(sx[0])
        fx1 = float(sx[-1])
        if fx1 <= fx0:
            fx1 = fx0 * 10.0 if self.log_x else fx0 + 1.0
        fy0, fy1 = self._analog_data_y_bounds()
        return self._tx(fx0), self._tx(fx1), fy0, fy1

    def _visible_analog_entries(self) -> list[tuple[WaveEntry, AnalogTraceData]]:
        if not self.wf:
            return []
        out: list[tuple[WaveEntry, AnalogTraceData]] = []

        def walk(items: list[WaveEntry]) -> None:
            for e in items:
                if not e.visible:
                    continue
                if e.kind == "group":
                    if not e.collapsed:
                        walk(e.children)
                elif e.kind == "analog":
                    t = self.wf.find_analog(e.name)
                    if t is not None and not t.is_scale:
                        out.append((e, t))

        walk(self.entries)
        return out

    def _digital_rows(self) -> list[tuple[str, object]]:
        if not self.wf:
            return []
        rows: list[tuple[str, object]] = []

        def has_dig_content(items: list[WaveEntry]) -> bool:
            for e in items:
                if not e.visible:
                    continue
                if e.kind in ("digital", "bus", "divider"):
                    return True
                if e.kind == "group" and has_dig_content(e.children):
                    return True
            return False

        def walk(items: list[WaveEntry]) -> None:
            for e in items:
                if not e.visible:
                    continue
                if e.kind == "group":
                    if not has_dig_content(e.children):
                        continue
                    rows.append(("group", e))
                    if not e.collapsed:
                        walk(e.children)
                elif e.kind == "divider":
                    rows.append(("divider", e))
                elif e.kind == "bus":
                    pairs = bus_member_pairs(e, self.wf)
                    if pairs:
                        rows.append(("bus", (bus_label(e, self.wf), pairs, e)))
                elif e.kind == "digital":
                    tr = self.wf.find_digital(e.name)
                    if tr is not None:
                        rows.append(("bit", (tr, e)))

        walk(self.entries)
        return rows

    def _digital_row_height(self, kind: str) -> float:
        return {"group": 20.0, "divider": 16.0, "bus": 34.0, "bit": 30.0}.get(kind, 30.0)

    def _digital_row_rects(self, d_rect: QRectF) -> list[tuple[float, float, str, object]]:
        rows = self._digital_rows()
        if not rows or d_rect.height() <= 0:
            return []
        raw_hs = [self._digital_row_height(k) for k, _ in rows]
        total = sum(raw_hs)
        scale = min(1.0, d_rect.height() / max(1.0, total))
        out: list[tuple[float, float, str, object]] = []
        y = d_rect.top()
        for (kind, payload), rh in zip(rows, raw_hs):
            h = rh * scale
            out.append((y, h, kind, payload))
            y += h
        return out

    def _visible_digital_tracks(self) -> list[DigitalTrackData]:
        if not self.wf:
            return []
        seen: set[int] = set()
        tracks: list[DigitalTrackData] = []
        for kind, payload in self._digital_rows():
            if kind == "bit":
                tr, _entry = payload
                if id(tr) not in seen:
                    seen.add(id(tr))
                    tracks.append(tr)
            elif kind == "bus":
                _lbl, pairs, _entry = payload
                for _, tr in pairs:
                    if id(tr) not in seen:
                        seen.add(id(tr))
                        tracks.append(tr)
        return tracks

    def _layout_rects(self) -> tuple[QRectF, QRectF]:
        left, right, top, bottom = 124.0, 18.0, 22.0, 36.0
        w = max(10.0, self.width() - left - right)
        h = max(10.0, self.height() - top - bottom)
        rows = self._digital_rows()
        raw_dig = sum(self._digital_row_height(k) for k, _ in rows) if rows else 0.0
        dig_h = min(h * 0.50, raw_dig) if raw_dig > 0 else 0.0
        has_analog = bool(self._visible_analog_entries())
        if not has_analog and dig_h > 0:
            dig_h = min(h - 44.0, max(dig_h, h * 0.85))
        analog_h = max(40.0, h - dig_h - (8.0 if dig_h > 0 else 0.0))
        analog_rect = QRectF(left, top, w, analog_h)
        dig_rect = QRectF(left, top + analog_h + (8.0 if dig_h > 0 else 0.0), w, dig_h)
        return analog_rect, dig_rect

    def _x_to_px(self, x: float, rect: QRectF) -> float:
        tx0, tx1 = self._tx(self.x_min), self._tx(self.x_max)
        return rect.left() + (self._tx(x) - tx0) / max(1e-30, tx1 - tx0) * rect.width()

    def _px_to_x(self, px: float, rect: QRectF) -> float:
        tx0, tx1 = self._tx(self.x_min), self._tx(self.x_max)
        tx = tx0 + (px - rect.left()) / max(1.0, rect.width()) * (tx1 - tx0)
        return self._inv_tx(tx)

    def _y_to_px(self, y: float, rect: QRectF) -> float:
        return rect.bottom() - (y - self.y_min) / max(1e-30, self.y_max - self.y_min) * rect.height()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(self.rect(), BG_DARK)

        a_rect, d_rect = self._layout_rects()
        p.fillRect(a_rect, BG_PLOT)
        if not (self.wf and self.wf.scale is not None):
            self._legend_hits = []
            p.setPen(QPen(AXIS_COLOR, 1.0))
            p.drawRect(a_rect)
            p.setPen(TEXT_COLOR)
            p.setFont(QFont("Segoe UI", 12, QFont.Weight.DemiBold))
            p.drawText(
                a_rect.adjusted(20, -18, -20, -18),
                Qt.AlignmentFlag.AlignCenter,
                "No waveform loaded",
            )
            p.setPen(MUTED_TEXT_COLOR)
            p.setFont(QFont("Segoe UI", 9))
            p.drawText(
                a_rect.adjusted(20, 26, -20, 26),
                Qt.AlignmentFlag.AlignCenter,
                "Open a MixSim waveform file (Ctrl+O) or run a simulation.\n"
                "Scroll: Zoom X   •   Alt+Scroll: Zoom Y   •   Shift+Scroll: Pan X   •   Ctrl+Scroll: Pan Y",
            )
            return

        if d_rect.height() > 0:
            p.fillRect(d_rect, BG_PLOT)

        self._draw_grid(p, a_rect, d_rect)

        if self.wf and self.wf.scale is not None:
            sx = self.wf.scale.real
            buckets = max(64, int(a_rect.width()))
            tx0, tx1 = self._tx(self.x_min), self._tx(self.x_max)
            vis_analog = self._visible_analog_entries()
            dig_rows = self._digital_rows() if d_rect.height() > 0 else []
            has_hl = self._has_active_highlight(vis_analog, dig_rows)
            hl = self.highlighted_entry

            # Draw non-highlighted traces first, then highlighted trace on top so it stands out.
            ordered_analog = [pair for pair in vis_analog if pair[0] is not hl]
            ordered_analog.extend(pair for pair in vis_analog if pair[0] is hl)

            p.save()
            p.setClipRect(a_rect)
            for entry, t in ordered_analog:
                if len(t.real) == 0:
                    continue
                ys = self._trace_y(t)
                base_col = QColor(entry.color) if entry.color else t.color
                dx, dy = decimate_minmax_np(sx, ys, self.x_min, self.x_max, buckets)
                if len(dx) == 0:
                    continue
                tdx = self._scale_x_arr(dx)
                px = a_rect.left() + (tdx - tx0) / max(1e-30, tx1 - tx0) * a_rect.width()
                py = a_rect.bottom() - (dy - self.y_min) / max(1e-30, self.y_max - self.y_min) * a_rect.height()
                if entry.radix == "step" and len(px) >= 2:
                    pts = [QPointF(float(px[0]), float(py[0]))]
                    for i in range(1, len(px)):
                        pts.append(QPointF(float(px[i]), float(py[i - 1])))
                        pts.append(QPointF(float(px[i]), float(py[i])))
                else:
                    pts = [QPointF(float(px[i]), float(py[i])) for i in range(len(px))]
                poly = QPolygonF(pts)
                if has_hl and entry is hl:
                    glow = QColor(base_col.red(), base_col.green(), base_col.blue(), 65)
                    p.setPen(QPen(glow, 5.5))
                    p.drawPolyline(poly)
                    p.setPen(QPen(base_col, 2.8))
                    p.drawPolyline(poly)
                elif has_hl:
                    dim = QColor(base_col.red(), base_col.green(), base_col.blue(), 70)
                    p.setPen(QPen(dim, 1.1))
                    p.drawPolyline(poly)
                else:
                    p.setPen(QPen(base_col, 1.5))
                    p.drawPolyline(poly)
            if vis_analog:
                self._draw_analog_legend(p, a_rect, vis_analog, has_hl)
            else:
                self._legend_hits = []
            p.restore()

            if d_rect.height() > 0:
                self._draw_digital(p, d_rect, has_hl)

            self._draw_markers(p, a_rect, d_rect)

        if self._dragging == "box_zoom":
            x0 = max(a_rect.left(), min(a_rect.right(), min(self._box_start.x(), self._box_end.x())))
            x1 = max(a_rect.left(), min(a_rect.right(), max(self._box_start.x(), self._box_end.x())))
            bottom = d_rect.bottom() if d_rect.height() > 0 else a_rect.bottom()
            box = QRectF(x0, a_rect.top(), max(1.0, x1 - x0), bottom - a_rect.top())
            p.fillRect(box, QColor(ZOOM_BOX_COLOR.red(), ZOOM_BOX_COLOR.green(), ZOOM_BOX_COLOR.blue(), 42))
            p.setPen(QPen(ZOOM_BOX_COLOR, 1.2, Qt.PenStyle.DashLine))
            p.drawRect(box)
            if x1 - x0 > 28:
                dt = self._px_to_x(x1, a_rect) - self._px_to_x(x0, a_rect)
                p.setPen(QColor("#eef4fb"))
                p.setFont(QFont("Consolas", 8))
                p.drawText(box.adjusted(0, 4, 0, 0), Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter, f"Δ {format_eng(dt, self.x_unit)}")

        p.setPen(QPen(AXIS_COLOR, 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(a_rect)
        if d_rect.height() > 0:
            p.drawRect(d_rect)

    def _draw_analog_legend(
        self,
        p: QPainter,
        a_rect: QRectF,
        vis_analog: list[tuple[WaveEntry, AnalogTraceData]],
        has_hl: bool = False,
    ) -> None:
        """Draw a clickable translucent trace legend in the top-left corner of the analog grid."""
        self._legend_hits = []
        normal_f = QFont("Consolas", 8)
        bold_f = QFont("Consolas", 8, QFont.Weight.Bold)
        p.setFont(normal_f)
        fm = p.fontMetrics()
        max_show = min(len(vis_analog), 10)
        x = a_rect.left() + 8.0
        y = a_rect.top() + 6.0
        row_h = 18.0
        hl = self.highlighted_entry
        for entry, t in vis_analog[:max_show]:
            is_hl = has_hl and (entry is hl)
            col = QColor(entry.color) if entry.color else t.color
            label = t.name + (" [step]" if entry.radix == "step" else "")
            p.setFont(bold_f if is_hl else normal_f)
            fm = p.fontMetrics()
            chip_w = 10.0 + 5.0 + fm.horizontalAdvance(label) + 12.0
            if x + chip_w > a_rect.right() - 8.0 and x > a_rect.left() + 10.0:
                x = a_rect.left() + 8.0
                y += row_h + 3.0
            if y + row_h > a_rect.bottom() - 4.0:
                break
            chip = QRectF(x, y, chip_w, row_h)
            self._legend_hits.append((chip, entry))
            if is_hl:
                p.fillRect(chip, QColor(col.red(), col.green(), col.blue(), 55))
                p.setPen(QPen(col, 1.8))
                p.drawRect(chip)
                p.fillRect(QRectF(x + 5.0, y + 5.0, 9.0, 8.0), col)
                p.setPen(QColor("#ffffff"))
            elif has_hl:
                dim_col = QColor(col.red(), col.green(), col.blue(), 95)
                p.fillRect(chip, QColor(18, 22, 29, 150))
                p.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 60), 1.0))
                p.drawRect(chip)
                p.fillRect(QRectF(x + 5.0, y + 6.0, 9.0, 6.0), dim_col)
                p.setPen(QColor(TEXT_COLOR.red(), TEXT_COLOR.green(), TEXT_COLOR.blue(), 120))
            else:
                p.fillRect(chip, QColor(18, 22, 29, 195))
                p.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 120), 1.0))
                p.drawRect(chip)
                p.fillRect(QRectF(x + 5.0, y + 6.0, 9.0, 6.0), col)
                p.setPen(TEXT_COLOR)
            p.drawText(
                QRectF(x + 18.0, y, chip_w - 22.0, row_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                label,
            )
            x += chip_w + 5.0
        p.setFont(normal_f)
        if len(vis_analog) > max_show and x + 48.0 < a_rect.right():
            p.setPen(MUTED_TEXT_COLOR)
            p.drawText(QRectF(x, y, 48.0, row_h), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"+{len(vis_analog) - max_show} more")

    def _draw_grid(self, p: QPainter, a_rect: QRectF, d_rect: QRectF) -> None:
        """Draw world-anchored grid lines and highlighted zero origins."""
        normal_font = QFont("Consolas", 8)
        bold_font = QFont("Consolas", 8, QFont.Weight.Bold)
        p.setFont(normal_font)
        axis_bottom = d_rect.bottom() if d_rect.height() > 0 else a_rect.bottom()
        target_x = max(4, min(12, int(a_rect.width() / 110)))
        target_y = max(3, min(10, int(a_rect.height() / 56)))

        if self.log_x:
            x_major, x_minor = _log_ticks(self.x_min, self.x_max)
        else:
            x_major, x_minor = _nice_ticks(self.x_min, self.x_max, target=target_x), []

        x_span = max(1e-30, self.x_max - self.x_min)
        y_span = max(1e-30, self.y_max - self.y_min)
        x_zero_eps = x_span * 1e-9
        y_zero_eps = y_span * 1e-9

        # Minor vertical lines (log X sub-decades)
        p.save()
        p.setClipRect(QRectF(a_rect.left(), a_rect.top(), a_rect.width(), axis_bottom - a_rect.top()))
        if x_minor:
            p.setPen(QPen(GRID_MINOR_COLOR, 1.0))
            for x in x_minor:
                px = self._x_to_px(x, a_rect)
                p.drawLine(QPointF(px, a_rect.top()), QPointF(px, axis_bottom))

        # Major vertical lines anchored in world coordinates
        p.setPen(QPen(GRID_COLOR, 1.0, Qt.PenStyle.DotLine))
        for x in x_major:
            if not self.log_x and abs(x) <= x_zero_eps:
                continue
            px = self._x_to_px(x, a_rect)
            p.drawLine(QPointF(px, a_rect.top()), QPointF(px, axis_bottom))

        # Horizontal lines anchored in world coordinates
        y_ticks = _nice_ticks(self.y_min, self.y_max, target=target_y)
        for y in y_ticks:
            if abs(y) <= y_zero_eps:
                continue
            py = self._y_to_px(y, a_rect)
            if a_rect.top() <= py <= a_rect.bottom():
                p.drawLine(QPointF(a_rect.left(), py), QPointF(a_rect.right(), py))

        # Highlighted grid origins (horizontal y=0 and vertical x=0)
        origin_pen = QPen(GRID_ORIGIN_COLOR, 1.6, Qt.PenStyle.SolidLine)
        p.setPen(origin_pen)
        if not self.log_x and self.x_min <= 0.0 <= self.x_max:
            px0 = self._x_to_px(0.0, a_rect)
            p.drawLine(QPointF(px0, a_rect.top()), QPointF(px0, axis_bottom))
        if self.y_min <= 0.0 <= self.y_max:
            py0 = self._y_to_px(0.0, a_rect)
            if a_rect.top() <= py0 <= a_rect.bottom():
                p.drawLine(QPointF(a_rect.left(), py0), QPointF(a_rect.right(), py0))
        p.restore()

        # Axis tick labels (skip colliding labels; bold + brighten zero origin labels)
        last_lbl_px = -1e9
        for x in x_major:
            px = self._x_to_px(x, a_rect)
            if px < a_rect.left() - 2 or px > a_rect.right() + 2:
                continue
            if px - last_lbl_px < 52:
                continue
            last_lbl_px = px
            is_zero = (not self.log_x) and abs(x) <= x_zero_eps
            p.setFont(bold_font if is_zero else normal_font)
            p.setPen(QColor("#eef4fb") if is_zero else TEXT_COLOR)
            p.drawText(
                QRectF(px - 38, axis_bottom + 4, 76, 18),
                Qt.AlignmentFlag.AlignCenter,
                format_eng(0.0 if is_zero else x, self.x_unit),
            )

        y_unit = ""
        if self.wf and any(t.visible and t.is_complex for t in self.wf.analog):
            y_unit = "dB" if self.ac_mode == "mag_db" else ("°" if self.ac_mode == "phase" else "")
        last_y_px = 1e9
        for y in y_ticks:
            py = self._y_to_px(y, a_rect)
            if py < a_rect.top() - 2 or py > a_rect.bottom() + 2:
                continue
            if abs(last_y_px - py) < 16:
                continue
            last_y_px = py
            is_zero = abs(y) <= y_zero_eps
            p.setFont(bold_font if is_zero else normal_font)
            p.setPen(QColor("#eef4fb") if is_zero else TEXT_COLOR)
            p.drawText(
                QRectF(2, py - 9, a_rect.left() - 8, 18),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                format_eng(0.0 if is_zero else y, y_unit),
            )
        p.setFont(normal_font)

    def _draw_bus_analog(
        self,
        p: QPainter,
        d_rect: QRectF,
        top: float,
        row_h: float,
        members: list[tuple[int, DigitalTrackData]],
        col: QColor,
        interpolate: bool,
        pen_width: float = 1.5,
    ) -> None:
        ts = np.unique(np.concatenate([tr.times for _, tr in members if len(tr.times) > 0]))
        if len(ts) == 0:
            return
        max_bit = max(b for b, _ in members)
        full_scale = float(max(1, (1 << (max_bit + 1)) - 1))
        edges = ts[(ts > self.x_min) & (ts < self.x_max)]
        sample_ts = [self.x_min, *[float(e) for e in edges], self.x_max]
        y_hi = top + 5.0
        y_lo = top + row_h - 5.0

        pts: list[QPointF] = []
        last_px_y: Optional[float] = None
        for i, t in enumerate(sample_ts):
            probe = t + 1e-18 * (self.x_max - self.x_min) if i == 0 else t
            val, _flag = bus_int_at(members, probe)
            if val is None:
                continue
            px = self._x_to_px(t, d_rect)
            py = y_lo - (float(val) / full_scale) * (y_lo - y_hi)
            if not interpolate and last_px_y is not None:
                pts.append(QPointF(px, last_px_y))
            pts.append(QPointF(px, py))
            last_px_y = py
        if len(pts) >= 2:
            p.setPen(QPen(col, pen_width))
            p.drawPolyline(QPolygonF(pts))

    def _draw_digital(self, p: QPainter, d_rect: QRectF, has_hl: bool = False) -> None:
        geom = self._digital_row_rects(d_rect)
        if not geom:
            return
        p.save()
        p.setClipRect(QRectF(0, d_rect.top(), self.width(), d_rect.height()))
        normal_f = QFont("Consolas", 8)
        bold_f = QFont("Consolas", 8, QFont.Weight.Bold)
        p.setFont(normal_f)
        hl = self.highlighted_entry

        sig_row_idx = 0
        for top, row_h, kind, payload in geom:
            bot = top + row_h
            y_hi = top + 5
            y_lo = bot - 5
            y_mid = 0.5 * (y_hi + y_lo)

            if kind == "group":
                entry: WaveEntry = payload
                p.fillRect(QRectF(0, top, self.width(), row_h), QColor("#1b2330"))
                p.setPen(QPen(QColor("#2c3a4f"), 1.0))
                p.drawLine(QPointF(0, bot), QPointF(self.width(), bot))
                glyph = "▶" if entry.collapsed else "▼"
                p.setPen(QColor("#9fb0c7"))
                p.setFont(normal_f)
                p.drawText(
                    QRectF(6, top, d_rect.left() - 10, row_h),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    f"{glyph} {entry.name}",
                )
                continue

            if kind == "divider":
                entry = payload
                p.fillRect(QRectF(0, top, self.width(), row_h), QColor("#131820"))
                p.setPen(QPen(QColor("#334155"), 1.0, Qt.PenStyle.DashLine))
                p.drawLine(QPointF(d_rect.left(), y_mid), QPointF(d_rect.right(), y_mid))
                if entry.name.strip():
                    p.setPen(MUTED_TEXT_COLOR)
                    p.setFont(normal_f)
                    p.drawText(
                        QRectF(d_rect.left() + 8, top, d_rect.width() - 16, row_h),
                        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                        entry.name,
                    )
                continue

            if sig_row_idx % 2 == 1:
                p.fillRect(QRectF(d_rect.left(), top, d_rect.width(), row_h), QColor(255, 255, 255, 7))
            sig_row_idx += 1

            if kind == "bus":
                label, members, entry = payload
                is_hl = has_hl and (entry is hl)
                base_col = QColor(entry.color) if entry.color else QColor("#70e000")
                col = QColor(base_col.red(), base_col.green(), base_col.blue(), 80 if (has_hl and not is_hl) else 255)
                if is_hl:
                    p.fillRect(QRectF(0, top, self.width(), row_h), QColor(base_col.red(), base_col.green(), base_col.blue(), 32))
                p.setPen(QPen(GRID_COLOR, 1.0))
                p.drawLine(QPointF(d_rect.left(), bot), QPointF(d_rect.right(), bot))
                p.fillRect(QRectF(2 if is_hl else 3, top + 3 if is_hl else top + 4, 6 if is_hl else 4, max(4.0, row_h - (6 if is_hl else 8))), col)
                p.setFont(bold_f if is_hl else normal_f)
                lbl_col = QColor("#ffffff") if is_hl else (
                    QColor(base_col.red(), base_col.green(), base_col.blue(), 110) if (has_hl and not is_hl) else (
                        QColor(entry.color) if entry.color else TEXT_COLOR
                    )
                )
                p.setPen(lbl_col)
                fm_d = p.fontMetrics()
                elided = fm_d.elidedText(label, Qt.TextElideMode.ElideLeft, int(d_rect.left() - 18))
                p.drawText(
                    QRectF(10, top, d_rect.left() - 16, row_h),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    elided,
                )
                if entry.radix in ("analog_step", "analog_linear"):
                    self._draw_bus_analog(
                        p, d_rect, top, row_h, members, col,
                        interpolate=(entry.radix == "analog_linear"),
                        pen_width=2.4 if is_hl else (1.1 if has_hl else 1.5),
                    )
                    continue
                segs = _bus_segments(members, self.x_min, self.x_max, entry.radix)
                for t0, t1, txt in segs:
                    x0 = self._x_to_px(t0, d_rect)
                    x1 = self._x_to_px(t1, d_rect)
                    w = x1 - x0
                    if w < 1.5:
                        p.fillRect(QRectF(x0, y_hi, max(1.0, w), y_lo - y_hi), QColor("#2a4d69"))
                        continue
                    bevel = min(4.0, w * 0.25)
                    raw_seg = QColor("#ff595e") if txt == "X" else (QColor("#ffca3a") if txt == "Z" else base_col)
                    seg_alpha = 80 if (has_hl and not is_hl) else 255
                    seg_col = QColor(raw_seg.red(), raw_seg.green(), raw_seg.blue(), seg_alpha)
                    poly = QPolygonF([
                        QPointF(x0, y_mid),
                        QPointF(x0 + bevel, y_hi),
                        QPointF(x1 - bevel, y_hi),
                        QPointF(x1, y_mid),
                        QPointF(x1 - bevel, y_lo),
                        QPointF(x0 + bevel, y_lo),
                    ])
                    p.setPen(QPen(seg_col, 2.2 if is_hl else 1.3))
                    fill_a = 60 if is_hl else (14 if has_hl else 35)
                    p.setBrush(QColor(raw_seg.red(), raw_seg.green(), raw_seg.blue(), fill_a))
                    p.drawPolygon(poly)
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    if w > 24:
                        p.setPen(QColor("#ffffff") if is_hl else QColor(TEXT_COLOR.red(), TEXT_COLOR.green(), TEXT_COLOR.blue(), 110 if (has_hl and not is_hl) else 255))
                        p.drawText(
                            QRectF(x0 + bevel, top + 2, w - 2 * bevel, row_h - 4),
                            Qt.AlignmentFlag.AlignCenter,
                            txt,
                        )
                continue

            tr, entry = payload
            is_hl = has_hl and (entry is hl)
            custom_col = QColor(entry.color) if entry.color else None
            bar_base = custom_col or LOGIC_COLORS[1]
            alpha = 80 if (has_hl and not is_hl) else 255
            if is_hl:
                p.fillRect(QRectF(0, top, self.width(), row_h), QColor(bar_base.red(), bar_base.green(), bar_base.blue(), 32))
            p.setPen(QPen(GRID_COLOR, 1.0))
            p.drawLine(QPointF(d_rect.left(), bot), QPointF(d_rect.right(), bot))
            p.fillRect(QRectF(2 if is_hl else 3, top + 3 if is_hl else top + 4, 6 if is_hl else 4, max(4.0, row_h - (6 if is_hl else 8))), QColor(bar_base.red(), bar_base.green(), bar_base.blue(), alpha))
            p.setFont(bold_f if is_hl else normal_f)
            lbl_base = custom_col or TEXT_COLOR
            p.setPen(QColor("#ffffff") if is_hl else QColor(lbl_base.red(), lbl_base.green(), lbl_base.blue(), 110 if (has_hl and not is_hl) else 255))
            fm_d = p.fontMetrics()
            elided = fm_d.elidedText(tr.name, Qt.TextElideMode.ElideLeft, int(d_rect.left() - 18))
            p.drawText(
                QRectF(10, top, d_rect.left() - 16, row_h),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                elided,
            )
            if len(tr.times) == 0:
                continue
            i0 = max(0, int(np.searchsorted(tr.times, self.x_min, side="right")) - 1)
            i1 = min(len(tr.times), int(np.searchsorted(tr.times, self.x_max, side="right")) + 1)
            if (i1 - i0) > max(64, int(d_rect.width() * 1.5)):
                x0 = self._x_to_px(max(self.x_min, float(tr.times[i0])), d_rect)
                x1 = self._x_to_px(min(self.x_max, float(tr.times[min(i1 - 1, len(tr.times) - 1)])), d_rect)
                band_col = custom_col or QColor("#70e000")
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(band_col.red(), band_col.green(), band_col.blue(), 150 if is_hl else (40 if has_hl else 110)))
                p.drawRect(QRectF(x0, y_hi, max(1.0, x1 - x0), y_lo - y_hi))
                p.setPen(QPen(QColor(band_col.red(), band_col.green(), band_col.blue(), alpha), 1.8 if is_hl else 1.0))
                p.drawLine(QPointF(x0, y_hi), QPointF(x1, y_hi))
                p.drawLine(QPointF(x0, y_lo), QPointF(x1, y_lo))
                p.setBrush(Qt.BrushStyle.NoBrush)
                continue
            pen_w = 2.4 if is_hl else (1.1 if has_hl else 1.5)
            for i in range(i0, i1):
                t0 = max(self.x_min, float(tr.times[i]))
                t1 = float(tr.times[i + 1]) if i + 1 < len(tr.times) else self.x_max
                if t0 > self.x_max:
                    break
                t1 = min(self.x_max, t1)
                x0 = self._x_to_px(t0, d_rect)
                x1 = self._x_to_px(t1, d_rect)
                st = int(tr.states[i])
                raw_col = custom_col if (custom_col and st in (0, 1)) else LOGIC_COLORS.get(st, QColor("#aaaaaa"))
                col = QColor(raw_col.red(), raw_col.green(), raw_col.blue(), alpha)
                p.setPen(QPen(col, pen_w))
                if st == 0:
                    p.drawLine(QPointF(x0, y_lo), QPointF(x1, y_lo))
                elif st == 1:
                    p.drawLine(QPointF(x0, y_hi), QPointF(x1, y_hi))
                else:
                    p.drawLine(QPointF(x0, y_mid), QPointF(x1, y_mid))
                if i + 1 < len(tr.times) and float(tr.times[i + 1]) <= self.x_max:
                    ns = int(tr.states[i + 1])
                    y_next = y_lo if ns == 0 else (y_hi if ns == 1 else y_mid)
                    y_cur = y_lo if st == 0 else (y_hi if st == 1 else y_mid)
                    p.drawLine(QPointF(x1, y_cur), QPointF(x1, y_next))
                if (x1 - x0) > 22:
                    lbl = "0" if st == 0 else ("1" if st == 1 else ("X" if st == 2 else "Z"))
                    p.drawText(
                        QRectF(x0, top + 2, x1 - x0, row_h - 4),
                        Qt.AlignmentFlag.AlignCenter,
                        lbl,
                    )
        p.restore()

    def _draw_markers(self, p: QPainter, a_rect: QRectF, d_rect: QRectF) -> None:
        if not self.point_markers and not self.line_markers:
            return
        p.save()
        bottom = d_rect.bottom() if d_rect.height() > 0 else a_rect.bottom()
        p.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
        y_unit = self._y_unit()

        # 1. Line markers (vertical X lines and horizontal Y lines)
        for m in self.line_markers:
            col = QColor(m.get("color") or MARKER_COLOR.name())
            is_sel = m["id"] == self.selected_marker_id
            pen_w = 2.0 if is_sel else 1.2
            p.setPen(QPen(col, pen_w, Qt.PenStyle.DashLine))
            note = str(m.get("note", "")).strip()
            lbl = m["label"] if not note else f"{m['label']}: {note[:12]}"
            if m["orientation"] == "v":
                px = self._x_to_px(m["value"], a_rect)
                if not (a_rect.left() - 1 <= px <= a_rect.right() + 1):
                    continue
                p.drawLine(QPointF(px, a_rect.top()), QPointF(px, bottom))
                if self.show_marker_labels:
                    txt = f"{lbl}  {format_eng(m['value'], self.x_unit)}"
                    bw = max(36.0, len(txt) * 6.2 + 8.0)
                    tr = QRectF(max(a_rect.left(), min(a_rect.right() - bw, px - bw * 0.5)), a_rect.top() - 18, bw, 16)
                    p.fillRect(tr, col)
                    p.setPen(QColor("#111111"))
                    p.drawText(tr, Qt.AlignmentFlag.AlignCenter, txt)
            else:
                py = self._y_to_px(m["value"], a_rect)
                if not (a_rect.top() - 1 <= py <= a_rect.bottom() + 1):
                    continue
                p.drawLine(QPointF(a_rect.left(), py), QPointF(a_rect.right(), py))
                if self.show_marker_labels:
                    txt = f"{lbl}  {format_eng(m['value'], y_unit)}"
                    bw = max(36.0, len(txt) * 6.2 + 8.0)
                    tr = QRectF(a_rect.right() - bw - 4, max(a_rect.top() + 2, min(a_rect.bottom() - 18, py - 8)), bw, 16)
                    p.fillRect(tr, col)
                    p.setPen(QColor("#111111"))
                    p.drawText(tr, Qt.AlignmentFlag.AlignCenter, txt)

        # 2. Point markers (dot/diamond + callout box on curve or grid)
        for m in self.point_markers:
            px = self._x_to_px(m["x"], a_rect)
            py = self._y_to_px(m["y"], a_rect)
            if not (a_rect.left() - 2 <= px <= a_rect.right() + 2 and a_rect.top() - 2 <= py <= a_rect.bottom() + 2):
                continue
            col = QColor(m.get("color") or MARKER_COLOR.name())
            is_sel = m["id"] == self.selected_marker_id
            r = 5.5 if is_sel else 4.2
            p.setPen(QPen(QColor("#111111") if not is_sel else QColor("#ffffff"), 1.3))
            p.setBrush(col)
            p.drawEllipse(QPointF(px, py), r, r)
            if self.show_marker_labels:
                note = str(m.get("note", "")).strip()
                head = m["label"] if not note else f"{m['label']}: {note[:10]}"
                txt = f"{head} ({format_eng(m['x'], self.x_unit)}, {format_eng(m['y'], y_unit)})"
                bw = len(txt) * 6.1 + 10.0
                bx = px + 8.0 if (px + 8.0 + bw <= a_rect.right()) else max(a_rect.left() + 2, px - bw - 8.0)
                by = py - 20.0 if (py - 20.0 >= a_rect.top() + 2) else min(a_rect.bottom() - 18, py + 8.0)
                br = QRectF(bx, by, bw, 16.0)
                p.setPen(QPen(col, 1.0))
                p.setBrush(QColor(15, 21, 30, 228))
                p.drawRoundedRect(br, 3.0, 3.0)
                p.setPen(QColor("#eef4fb"))
                p.drawText(br, Qt.AlignmentFlag.AlignCenter, txt)
        p.restore()

    def _edit_marker_dialog(self, marker_id: str) -> None:
        kind, m = self.find_marker(marker_id)
        if m is None:
            return
        if kind == "line":
            prompt = f"Label for {m['label']} (value={format_eng(m['value'], self.x_unit if m['orientation'] == 'v' else self._y_unit())}):"
        else:
            prompt = f"Label for {m['label']}:"
        note, ok = QInputDialog.getText(self, f"Edit Marker {m['label']}", prompt, text=str(m.get("note", "")))
        if ok:
            m["note"] = note.strip()
            self.markers_changed.emit()
            self.update()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.selected_marker_id:
            self.delete_marker(self.selected_marker_id)
            event.accept()
            return
        super().keyPressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        a_rect, d_rect = self._layout_rects()
        hit = self._hit_marker(event.position(), a_rect, d_rect)
        if hit is not None:
            self._edit_marker_dialog(hit)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        a_rect, d_rect = self._layout_rects()
        pos = event.position()
        self._last_pos = pos
        if event.button() == Qt.MouseButton.RightButton:
            hit = self._hit_marker(pos, a_rect, d_rect)
            if hit is not None:
                self.selected_marker_id = hit
                self.markers_changed.emit()
                self.update()
                menu = QMenu(self)
                menu.addAction("Edit Label…", lambda: self._edit_marker_dialog(hit))
                kind, m = self.find_marker(hit)
                if kind == "line" and m is not None:
                    def _set_val(mk=m) -> None:
                        val_str, ok = QInputDialog.getText(self, f"Set {mk['label']} Value", "Value:", text=f"{mk['value']:g}")
                        if ok:
                            try:
                                mk["value"] = float(val_str.strip())
                                self.markers_changed.emit()
                                self.update()
                            except ValueError:
                                pass
                    menu.addAction("Set Exact Value…", _set_val)
                menu.addAction("Delete Marker", lambda: self.delete_marker(hit))
                menu.addSeparator()
                menu.addAction("Clear All Markers", self.clear_markers)
                menu.exec(event.globalPosition().toPoint())
                event.accept()
                return
            self._push_zoom_state()
            self._dragging = "pan"
            return

        if event.button() == Qt.MouseButton.LeftButton:
            for chip_rect, entry in self._legend_hits:
                if chip_rect.contains(pos):
                    next_hl = None if self.highlighted_entry is entry else entry
                    self.set_highlighted_entry(next_hl, emit=True)
                    event.accept()
                    return
            # Grab & drag existing marker regardless of active tool
            hit = self._hit_marker(pos, a_rect, d_rect)
            if hit is not None:
                self.selected_marker_id = hit
                kind, _m = self.find_marker(hit)
                self._dragging = f"{'pt' if kind == 'point' else 'ln'}:{hit}"
                self.markers_changed.emit()
                self.update()
                event.accept()
                return
            # Placement modes
            inside_x = a_rect.left() <= pos.x() <= a_rect.right()
            bottom = d_rect.bottom() if d_rect.height() > 0 else a_rect.bottom()
            if self.wf and self.wf.scale is not None and inside_x and a_rect.top() <= pos.y() <= bottom:
                if self.drag_mode == "point_marker" and pos.y() <= a_rect.bottom():
                    xv = self._px_to_x(pos.x(), a_rect)
                    if self.snap_markers and not bool(event.modifiers() & Qt.KeyboardModifier.AltModifier):
                        xv = snap_time_to_edge(xv, self._visible_digital_tracks(), self.x_min, self.x_max, a_rect.width(), self.log_x)
                    tname, sx, sy = self._snap_point_to_trace(xv, pos.y(), a_rect)
                    self.add_point_marker(sx, sy, trace=tname)
                    event.accept()
                    return
                if self.drag_mode == "v_line":
                    xv = self._px_to_x(pos.x(), a_rect)
                    if self.snap_markers and not bool(event.modifiers() & Qt.KeyboardModifier.AltModifier):
                        xv = snap_time_to_edge(xv, self._visible_digital_tracks(), self.x_min, self.x_max, a_rect.width(), self.log_x)
                    self.add_line_marker("v", xv)
                    event.accept()
                    return
                if self.drag_mode == "h_line" and pos.y() <= a_rect.bottom():
                    self.add_line_marker("h", self._px_to_y(pos.y(), a_rect))
                    event.accept()
                    return
            if self.drag_mode == "pan" or bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                self._push_zoom_state()
                self._dragging = "pan"
            else:
                self.selected_marker_id = None
                self._dragging = "box_zoom"
                self._box_start = pos
                self._box_end = pos
            return

        if event.button() == Qt.MouseButton.MiddleButton:
            self._push_zoom_state()
            self._dragging = "pan"
            return

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.unsetCursor()
        self.hover_changed.emit("")
        super().leaveEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        a_rect, d_rect = self._layout_rects()
        pos = event.position()
        if not self._dragging:
            if any(chip_rect.contains(pos) for chip_rect, _entry in self._legend_hits):
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            elif self._hit_marker(pos, a_rect, d_rect) is not None:
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            elif self.drag_mode in ("point_marker", "v_line", "h_line"):
                self.setCursor(Qt.CursorShape.CrossCursor)
            else:
                self.unsetCursor()
            if self.wf and self.wf.scale is not None:
                inside_x = a_rect.left() <= pos.x() <= a_rect.right()
                bottom = d_rect.bottom() if d_rect.height() > 0 else a_rect.bottom()
                if inside_x and a_rect.top() <= pos.y() <= bottom:
                    xv = self._px_to_x(pos.x(), a_rect)
                    if pos.y() <= a_rect.bottom():
                        yv = self._px_to_y(pos.y(), a_rect)
                        self.hover_changed.emit(f"X: {format_eng(xv, self.x_unit)}   Y: {format_eng(yv, self._y_unit())}")
                    else:
                        self.hover_changed.emit(f"X: {format_eng(xv, self.x_unit)}")
                else:
                    self.hover_changed.emit("")
            return
        if self._dragging.startswith("pt:"):
            mid = self._dragging[3:]
            _, m = self.find_marker(mid)
            if m is not None:
                xv = max(self.x_min, min(self.x_max, self._px_to_x(pos.x(), a_rect)))
                if m.get("trace") and self.wf and self.wf.scale is not None:
                    tr = self.wf.find_analog(m["trace"])
                    if tr is not None and len(tr.real) == len(self.wf.scale.real):
                        sx = self.wf.scale.real
                        xc = max(float(sx[0]), min(float(sx[-1]), xv))
                        m["x"] = xc
                        m["y"] = float(np.interp(xc, sx, self._trace_y(tr)))
                    else:
                        m["x"], m["y"] = xv, self._px_to_y(pos.y(), a_rect)
                else:
                    m["x"], m["y"] = xv, self._px_to_y(pos.y(), a_rect)
                self.markers_changed.emit()
                self.update()
        elif self._dragging.startswith("ln:"):
            mid = self._dragging[3:]
            _, m = self.find_marker(mid)
            if m is not None:
                if m["orientation"] == "v":
                    xv = max(self.x_min, min(self.x_max, self._px_to_x(pos.x(), a_rect)))
                    if self.snap_markers and not bool(event.modifiers() & Qt.KeyboardModifier.AltModifier):
                        xv = snap_time_to_edge(xv, self._visible_digital_tracks(), self.x_min, self.x_max, a_rect.width(), self.log_x)
                    m["value"] = xv
                else:
                    m["value"] = self._px_to_y(pos.y(), a_rect)
                self.markers_changed.emit()
                self.update()
        elif self._dragging == "box_zoom":
            self._box_end = pos
            self.update()
        elif self._dragging == "pan":
            tx0, tx1 = self._tx(self.x_min), self._tx(self.x_max)
            dtx = (pos.x() - self._last_pos.x()) / max(1.0, a_rect.width()) * (tx1 - tx0)
            dy = (pos.y() - self._last_pos.y()) / max(1.0, a_rect.height()) * (self.y_max - self.y_min)
            self.x_min = self._inv_tx(tx0 - dtx)
            self.x_max = self._inv_tx(tx1 - dtx)
            self.y_min += dy
            self.y_max += dy
            self._last_pos = pos
            self.view_changed.emit()
            self.update()

    def mouseReleaseEvent(self, _event) -> None:  # noqa: N802
        if self._dragging == "box_zoom":
            a_rect, _ = self._layout_rects()
            x0 = max(a_rect.left(), min(a_rect.right(), min(self._box_start.x(), self._box_end.x())))
            x1 = max(a_rect.left(), min(a_rect.right(), max(self._box_start.x(), self._box_end.x())))
            if x1 - x0 >= 6.0:
                t0 = self._px_to_x(x0, a_rect)
                t1 = self._px_to_x(x1, a_rect)
                if t1 > t0:
                    self._push_zoom_state()
                    self.x_min = t0
                    self.x_max = t1
                    self.view_changed.emit()
        self._dragging = None
        self.update()

    def wheelEvent(self, event) -> None:  # noqa: N802
        delta = event.angleDelta().y()
        if delta == 0:
            # Qt swaps vertical wheel delta into X when Alt or Shift is held on some platforms.
            delta = event.angleDelta().x()
        if delta == 0:
            event.ignore()
            return
        steps = delta / 120.0
        mods = event.modifiers()
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)

        self._push_zoom_state()
        a_rect, _ = self._layout_rects()
        pos = event.position()

        if alt:
            # Alt + Scroll: change vertical grid size (zoom Y around cursor)
            factor = 0.8 ** steps
            cy = self.y_min + (a_rect.bottom() - pos.y()) / max(1.0, a_rect.height()) * (self.y_max - self.y_min)
            new_yspan = max(1e-18, (self.y_max - self.y_min) * factor)
            yfrac = (cy - self.y_min) / max(1e-30, self.y_max - self.y_min)
            self.y_min = cy - yfrac * new_yspan
            self.y_max = cy + (1.0 - yfrac) * new_yspan
        elif shift:
            # Shift + Scroll: move traces horizontally (pan X)
            tx0, tx1 = self._tx(self.x_min), self._tx(self.x_max)
            dtx = -steps * 0.15 * (tx1 - tx0)
            self.x_min = self._inv_tx(tx0 + dtx)
            self.x_max = self._inv_tx(tx1 + dtx)
        elif ctrl:
            # Ctrl + Scroll: move traces vertically (pan Y)
            dy = steps * 0.15 * (self.y_max - self.y_min)
            self.y_min += dy
            self.y_max += dy
        else:
            # Scroll: change horizontal grid size (zoom X around cursor)
            factor = 0.8 ** steps
            tx0, tx1 = self._tx(self.x_min), self._tx(self.x_max)
            tcx = self._tx(self._px_to_x(pos.x(), a_rect))
            new_tspan = max(1e-18, (tx1 - tx0) * factor)
            frac = (tcx - tx0) / max(1e-30, tx1 - tx0)
            self.x_min = self._inv_tx(tcx - frac * new_tspan)
            self.x_max = self._inv_tx(tcx + (1.0 - frac) * new_tspan)
        self.view_changed.emit()
        self.update()
        event.accept()


# ---------------------------------------------------------------------------
# FFT Spectrum Canvas
# ---------------------------------------------------------------------------

class SpectrumCanvas(_PlotBase):
    """Peak-preserving FFT magnitude spectrum viewer."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.freqs = np.empty(0)
        self.mag = np.empty(0)
        self.f0 = 0.0
        self.thd = 0.0
        self.title = ""

    def set_spectrum(self, title: str, freqs: np.ndarray, mag: np.ndarray, f0: float, thd: float) -> None:
        self.title = title
        self.freqs = freqs
        self.mag = mag
        self.f0 = f0
        self.thd = thd
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(self.rect(), BG_DARK)
        rect = QRectF(68, 28, max(10, self.width() - 86), max(10, self.height() - 60))
        p.fillRect(rect, BG_PLOT)
        p.setPen(TEXT_COLOR)
        p.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        info = f"{self.title}   |   Fundamental = {format_eng(self.f0, 'Hz')}   |   THD = {self.thd:.3f}%"
        p.drawText(QRectF(68, 4, rect.width(), 20), Qt.AlignmentFlag.AlignLeft, info)

        if len(self.freqs) > 1:
            db = 20.0 * np.log10(np.maximum(self.mag, 1e-12))
            y_lo = max(-140.0, float(np.min(db)))
            y_hi = max(y_lo + 10.0, float(np.max(db)) + 6.0)
            f_max = float(self.freqs[-1])
            fs, ds = _decimate_spectrum_max(self.freqs, db, max(64, int(rect.width())))
            pts = [
                QPointF(
                    rect.left() + float(fs[i]) / max(1e-30, f_max) * rect.width(),
                    rect.bottom() - (float(ds[i]) - y_lo) / (y_hi - y_lo) * rect.height(),
                )
                for i in range(len(fs))
            ]
            p.setPen(QPen(QColor("#4cc9f0"), 1.3))
            p.drawPolyline(QPolygonF(pts))

            p.setFont(QFont("Consolas", 8))
            p.setPen(TEXT_COLOR)
            for j in range(5):
                frac = j / 4
                p.drawText(
                    QRectF(2, rect.bottom() - frac * rect.height() - 8, 60, 16),
                    Qt.AlignmentFlag.AlignRight,
                    f"{y_lo + frac * (y_hi - y_lo):.0f} dB",
                )
                p.drawText(
                    QRectF(rect.left() + frac * rect.width() - 32, rect.bottom() + 4, 64, 16),
                    Qt.AlignmentFlag.AlignCenter,
                    format_eng(frac * f_max, "Hz"),
                )

        p.setPen(QPen(AXIS_COLOR, 1.0))
        p.drawRect(rect)


# ---------------------------------------------------------------------------
# Dialogs
# ---------------------------------------------------------------------------

class _BitSliceDialog(QDialog):
    def __init__(self, bus_name: str, width: int, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Slice Bus: {bus_name}")
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit(f"{bus_name}_slice")
        self.msb_spin = QSpinBox()
        self.lsb_spin = QSpinBox()
        self.msb_spin.setRange(0, width - 1)
        self.lsb_spin.setRange(0, width - 1)
        self.msb_spin.setValue(width - 1)
        self.lsb_spin.setValue(0)
        form.addRow("New Bus Name", self.name_edit)
        form.addRow("MSB Index", self.msb_spin)
        form.addRow("LSB Index", self.lsb_spin)
        lay.addLayout(form)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)


# ---------------------------------------------------------------------------
# Main Window
# ---------------------------------------------------------------------------

class WaveformAnalyzerWindow(QMainWindow):
    """Dark-mode docking Waveform Analyzer with GTKWave-style controls and sessions."""

    def __init__(self, initial_file: Optional[str | Path] = None) -> None:
        super().__init__()
        self.setWindowTitle("MixSim Data Display — Waveform Analyzer")
        if _APP_ICON.exists():
            self.setWindowIcon(QIcon(str(_APP_ICON)))
        self.resize(1340, 820)
        self.setStyleSheet(DARK_STYLESHEET)

        self.wf: Optional[WaveformData] = None
        self.entries: list[WaveEntry] = []
        self._split_buses: set[str] = set()
        self._math_exprs: list[str] = []
        self._current_file: Optional[Path] = None
        self._item_to_entry: dict[int, WaveEntry] = {}
        self._syncing_scrollbars = False
        self._syncing_highlight = False
        self._sb_drag_x: Optional[tuple[float, float, float]] = None
        self._sb_drag_y: Optional[tuple[float, float, float]] = None

        self._build_ui()
        set_window_app_id(
            self,
            "mixsim.waveform",
            _APP_ICON if _APP_ICON.exists() else None,
            "MixSim Waveform Viewer",
        )
        if initial_file:
            self.load_file(initial_file)

    def _build_ui(self) -> None:
        # Central tabbed display (created first so actions can bind directly)
        self.tabs = QTabWidget()
        self.canvas = WaveformCanvas()
        self.h_scroll = QScrollBar(Qt.Orientation.Horizontal)
        self.v_scroll = QScrollBar(Qt.Orientation.Vertical)
        self.h_scroll.setEnabled(False)
        self.v_scroll.setEnabled(False)
        self.h_scroll.sliderPressed.connect(lambda: self._begin_sb_drag("x"))
        self.h_scroll.sliderReleased.connect(lambda: setattr(self, "_sb_drag_x", None))
        self.h_scroll.valueChanged.connect(self._on_h_scroll)
        self.v_scroll.sliderPressed.connect(lambda: self._begin_sb_drag("y"))
        self.v_scroll.sliderReleased.connect(lambda: setattr(self, "_sb_drag_y", None))
        self.v_scroll.valueChanged.connect(self._on_v_scroll)

        wave_tab = QWidget()
        wave_grid = QGridLayout(wave_tab)
        wave_grid.setContentsMargins(0, 0, 0, 0)
        wave_grid.setSpacing(0)
        wave_grid.addWidget(self.canvas, 0, 0)
        wave_grid.addWidget(self.v_scroll, 0, 1)
        wave_grid.addWidget(self.h_scroll, 1, 0)
        hint_lbl = QLabel(
            "Scroll: Zoom X  •  Alt+Scroll: Zoom Y  •  Shift+Scroll: Pan X  •  "
            "Ctrl+Scroll: Pan Y  •  Mid-Drag: Pan  •  F: Fit All"
        )
        hint_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        hint_lbl.setStyleSheet(
            "background: #141920; color: #7e90a8; padding: 3px 10px; "
            "border-top: 1px solid #222a36; font-size: 11px;"
        )
        wave_grid.addWidget(hint_lbl, 2, 0, 1, 2)
        wave_grid.setRowStretch(0, 1)
        wave_grid.setColumnStretch(0, 1)

        self.spectrum = SpectrumCanvas()

        # Dedicated DC Operating Point table tab (shown automatically when mode == 'op').
        self.op_tab = QWidget()
        op_lay = QVBoxLayout(self.op_tab)
        op_lay.setContentsMargins(8, 8, 8, 8)
        op_top = QHBoxLayout()
        self.op_title_lbl = QLabel("DC Operating Point")
        self.op_title_lbl.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        self.op_title_lbl.setStyleSheet("color: #4cc9f0;")
        self.op_filter_edit = QLineEdit()
        self.op_filter_edit.setPlaceholderText("Filter nodes / currents…")
        self.op_filter_edit.setClearButtonEnabled(True)
        self.op_filter_edit.textChanged.connect(self._filter_op_table)
        op_copy_btn = QPushButton("Copy CSV")
        op_copy_btn.clicked.connect(self._copy_op_csv)
        op_top.addWidget(self.op_title_lbl)
        op_top.addStretch(1)
        op_top.addWidget(self.op_filter_edit)
        op_top.addWidget(op_copy_btn)
        op_lay.addLayout(op_top)

        self.op_table = QTableWidget(0, 4)
        self.op_table.setHorizontalHeaderLabels(["Signal", "Type", "Value", "Unit"])
        self.op_table.verticalHeader().setVisible(False)
        self.op_table.setSortingEnabled(True)
        self.op_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.op_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.op_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.op_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.op_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        op_lay.addWidget(self.op_table, stretch=1)

        self.wave_tab = wave_tab
        self.tabs.addTab(wave_tab, "Waveforms")
        self.tabs.addTab(self.spectrum, "FFT Spectrum")
        self.tabs.addTab(self.op_tab, "DC Operating Point")
        self.tabs.setTabVisible(2, False)
        self.setCentralWidget(self.tabs)

        open_act = QAction("Open Waveform (.bin)...", self)
        open_act.setShortcut("Ctrl+O")
        open_act.triggered.connect(self._open_dialog)

        save_sess_act = QAction("Save View Session...", self)
        save_sess_act.setShortcut("Ctrl+S")
        save_sess_act.triggered.connect(self._save_session_dialog)

        load_sess_act = QAction("Load View Session...", self)
        load_sess_act.setShortcut("Ctrl+Shift+O")
        load_sess_act.triggered.connect(self._load_session_dialog)

        reset_view_act = QAction("Reset Signal Layout", self)
        reset_view_act.triggered.connect(self._reset_layout)

        prefs_act = QAction("Preferences...", self)
        prefs_act.setShortcut("Ctrl+,")
        prefs_act.triggered.connect(self._open_preferences)

        open_tb_act = QAction("Open", self)
        open_tb_act.setToolTip("Open Waveform file (.bin / .mxsw) (Ctrl+O)")
        open_tb_act.triggered.connect(self._open_dialog)

        session_menu = QMenu(self)
        session_menu.addAction(save_sess_act)
        session_menu.addAction(load_sess_act)
        session_menu.addSeparator()
        session_menu.addAction(reset_view_act)
        session_btn = QToolButton()
        session_btn.setText("View Session ▾")
        session_btn.setToolTip("Save, load, or reset the current signal layout and markers")
        session_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        session_btn.setMenu(session_menu)

        fit_act = QAction("Fit All", self)
        fit_act.setToolTip("Fit entire waveform to view (F / Ctrl+0)")
        fit_act.setShortcuts([QKeySequence("F"), QKeySequence("Ctrl+0")])
        fit_act.triggered.connect(lambda: self.canvas.fit_all(record_history=True))
        self.fit_act = fit_act

        self.zoom_undo_act = QAction("↶", self)
        self.zoom_undo_act.setToolTip("Undo last zoom/pan (Ctrl+Shift+Z / Alt+Left / [)")
        self.zoom_undo_act.setShortcuts([QKeySequence("Ctrl+Shift+Z"), QKeySequence("Alt+Left"), QKeySequence("[")])
        self.zoom_undo_act.triggered.connect(self.canvas.zoom_undo)

        self.zoom_redo_act = QAction("↷", self)
        self.zoom_redo_act.setToolTip("Redo zoom/pan (Ctrl+Shift+Y / Alt+Right / ])")
        self.zoom_redo_act.setShortcuts([QKeySequence("Ctrl+Shift+Y"), QKeySequence("Alt+Right"), QKeySequence("]")])
        self.zoom_redo_act.triggered.connect(self.canvas.zoom_redo)

        mode_group = QActionGroup(self)
        self.box_zoom_act = QAction("Box Zoom", self)
        self.box_zoom_act.setCheckable(True)
        self.box_zoom_act.setChecked(True)
        self.box_zoom_act.setToolTip("Mouse drag mode: draw a box to zoom in (Shift+drag or middle-drag pans)")
        self.box_zoom_act.triggered.connect(lambda: setattr(self.canvas, "drag_mode", "box_zoom"))
        self.pan_act = QAction("Pan", self)
        self.pan_act.setCheckable(True)
        self.pan_act.setToolTip("Mouse drag mode: drag to pan horizontally and vertically")
        self.pan_act.triggered.connect(lambda: setattr(self.canvas, "drag_mode", "pan"))

        self.pt_marker_act = QAction("Point Marker", self)
        self.pt_marker_act.setCheckable(True)
        self.pt_marker_act.setToolTip("Click on the waveform grid or a curve to drop a point marker")
        self.pt_marker_act.triggered.connect(lambda: setattr(self.canvas, "drag_mode", "point_marker"))

        self.vline_act = QAction("V-Line", self)
        self.vline_act.setCheckable(True)
        self.vline_act.setToolTip("Click on the waveform grid to drop a vertical line marker")
        self.vline_act.triggered.connect(lambda: setattr(self.canvas, "drag_mode", "v_line"))

        self.hline_act = QAction("H-Line", self)
        self.hline_act.setCheckable(True)
        self.hline_act.setToolTip("Click on the waveform grid to drop a horizontal line marker")
        self.hline_act.triggered.connect(lambda: setattr(self.canvas, "drag_mode", "h_line"))

        for act in (self.box_zoom_act, self.pan_act, self.pt_marker_act, self.vline_act, self.hline_act):
            mode_group.addAction(act)

        self.snap_act = QAction("Snap Edges", self)
        self.snap_act.setCheckable(True)
        self.snap_act.setChecked(load_preferences().snap_to_edges)
        self.snap_act.setToolTip("Snap markers to nearby digital transitions while placing/dragging (hold Alt to bypass)")
        self.snap_act.triggered.connect(self._toggle_snap)

        self.log_x_act = QAction("Log X", self)
        self.log_x_act.setCheckable(True)
        self.log_x_act.setChecked(False)
        self.log_x_act.setToolTip("Toggle logarithmic horizontal axis")
        self.log_x_act.triggered.connect(self._toggle_log_x)

        clear_markers_act = QAction("Clear Markers", self)
        clear_markers_act.setToolTip("Remove all point and line markers")
        clear_markers_act.triggered.connect(self.canvas.clear_markers)
        self.clear_markers_act = clear_markers_act

        fmenu = self.menuBar().addMenu("&File")
        fmenu.addAction(open_act)
        fmenu.addSeparator()
        fmenu.addAction(save_sess_act)
        fmenu.addAction(load_sess_act)
        fmenu.addAction(reset_view_act)
        fmenu.addSeparator()
        fmenu.addAction(prefs_act)

        vmenu = self.menuBar().addMenu("&View")
        vmenu.addActions([self.box_zoom_act, self.pan_act, self.pt_marker_act, self.vline_act, self.hline_act])
        vmenu.addSeparator()
        vmenu.addActions([fit_act, self.zoom_undo_act, self.zoom_redo_act])
        vmenu.addSeparator()
        vmenu.addActions([self.snap_act, self.log_x_act, clear_markers_act])

        self.window_menu = self.menuBar().addMenu("&Window")

        tb = QToolBar("Main")
        tb.setMovable(False)
        tb.addAction(open_tb_act)
        tb.addWidget(session_btn)
        tb.addSeparator()
        tb.addActions([self.box_zoom_act, self.pan_act])
        tb.addSeparator()
        tb.addActions([self.pt_marker_act, self.vline_act, self.hline_act, clear_markers_act])
        tb.addSeparator()
        tb.addActions([fit_act, self.zoom_undo_act, self.zoom_redo_act])
        tb.addSeparator()
        tb.addActions([self.snap_act, self.log_x_act])
        tb.addSeparator()
        self.bus_tb_lbl = QLabel("Bus Format:")
        self.bus_tb_act_lbl = tb.addWidget(self.bus_tb_lbl)
        self.radix_combo = QComboBox()
        self.radix_combo.setMinimumWidth(84)
        self.radix_combo.addItems(["hex", "dec", "signed", "bin", "ascii", "analog_step", "analog_linear"])
        self.radix_combo.setToolTip("Set format for selected bus(es), or all buses when none is selected")
        self.radix_combo.currentTextChanged.connect(self._set_bus_radix)
        self.bus_tb_act_cb = tb.addWidget(self.radix_combo)
        self.ac_tb_lbl = QLabel("AC Plot:")
        self.ac_tb_act_lbl = tb.addWidget(self.ac_tb_lbl)
        self.ac_combo = QComboBox()
        self.ac_combo.setMinimumWidth(120)
        for label, key in (("Magnitude (dB)", "mag_db"), ("Phase (°)", "phase"), ("Real", "real")):
            self.ac_combo.addItem(label, key)
        self.ac_combo.setToolTip("Display mode for complex AC frequency-sweep results")
        self.ac_combo.currentIndexChanged.connect(self._on_ac_combo_changed)
        self.ac_tb_act_cb = tb.addWidget(self.ac_combo)
        # Hide mode-specific toolbar controls until matching data is loaded.
        self.bus_tb_act_lbl.setVisible(False)
        self.bus_tb_act_cb.setVisible(False)
        self.ac_tb_act_lbl.setVisible(False)
        self.ac_tb_act_cb.setVisible(False)
        self.addToolBar(tb)

        # Wire canvas signals now that toolbar actions exist
        self.canvas.markers_changed.connect(self._on_markers_changed)
        self.canvas.view_changed.connect(self._on_canvas_view_changed)
        self.canvas.hover_changed.connect(self._update_hover_readout)
        self.canvas.highlight_changed.connect(self._on_canvas_highlight_changed)

        # Left Dock: Signal filter + quick actions + inline style/color signal tree
        sig_panel = QWidget()
        sl = QVBoxLayout(sig_panel)
        sl.setContentsMargins(5, 5, 5, 5)
        sl.setSpacing(5)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(4)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter signals (e.g. clk*, v(out))")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._apply_signal_filter)
        self.regex_btn = QPushButton(".*")
        self.regex_btn.setCheckable(True)
        self.regex_btn.setFixedWidth(28)
        self.regex_btn.setToolTip("Toggle Regular Expression filter mode")
        self.regex_btn.toggled.connect(lambda _: self._apply_signal_filter(self.filter_edit.text()))
        filter_row.addWidget(self.filter_edit, stretch=1)
        filter_row.addWidget(self.regex_btn)
        sl.addLayout(filter_row)

        vis_row = QHBoxLayout()
        vis_row.setSpacing(4)
        for label, tip, fn in (
            ("All", "Show all signals in the grid", lambda: self._set_all_visible(True)),
            ("None", "Hide all signals from the grid", lambda: self._set_all_visible(False)),
            ("+ Group", "Create a collapsible signal group", self._add_group),
            ("+ Div", "Insert a horizontal divider line", self._add_divider),
            ("Bus", "Combine 2+ selected digital signals into a bus", self._combine_selected_signals),
        ):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.setStyleSheet("padding: 3px 6px; font-size: 11px;")
            b.clicked.connect(fn)
            vis_row.addWidget(b)
        sl.addLayout(vis_row)

        self.trace_tree = SignalTreeWidget()
        self.trace_tree.itemChanged.connect(self._on_trace_toggle)
        self.trace_tree.itemSelectionChanged.connect(self._on_tree_selection_changed)
        self.trace_tree.itemExpanded.connect(lambda it: self._on_group_expanded(it, False))
        self.trace_tree.itemCollapsed.connect(lambda it: self._on_group_expanded(it, True))
        self.trace_tree.structure_changed.connect(self._sync_entries_from_tree)
        self.trace_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.trace_tree.customContextMenuRequested.connect(self._on_tree_context_menu)
        sl.addWidget(self.trace_tree, stretch=1)

        sig_tip = QLabel("Click: highlight  •  Check: show/hide  •  Drag: reorder")
        sig_tip.setStyleSheet("color: #7e90a8; font-size: 10px;")
        sl.addWidget(sig_tip)

        self.sig_dock = QDockWidget("Signals", self)
        self.sig_dock.setWidget(sig_panel)
        self.sig_dock.setMinimumWidth(315)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.sig_dock)

        # Right Dock: Redesigned Signal Properties (adaptive to simulation mode; keeps all tools)
        self.right_tabs = QTabWidget()

        # Tab 1: Signal Properties (stats, AC plot option, markers & deltas)
        prop_tab = QWidget()
        pv = QVBoxLayout(prop_tab)
        pv.setContentsMargins(6, 6, 6, 6)
        pv.setSpacing(6)

        self.mode_badge_lbl = QLabel("TRANSIENT")
        self.mode_badge_lbl.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.mode_badge_lbl.setStyleSheet(
            "background-color: #132a3e; color: #4cc9f0; border: 1px solid #245172; "
            "border-radius: 4px; padding: 3px 8px; font-weight: bold; font-size: 10px;"
        )
        self.mode_info_lbl = QLabel("No waveform loaded")
        self.mode_info_lbl.setStyleSheet("color: #8ea0b8; font-size: 10px;")
        self.mode_info_lbl.setWordWrap(True)
        pv.addWidget(self.mode_badge_lbl)
        pv.addWidget(self.mode_info_lbl)

        # Inline AC Plot mode control (visible ONLY during AC sweep)
        self.ac_panel_box = QWidget()
        ac_pf = QFormLayout(self.ac_panel_box)
        ac_pf.setContentsMargins(0, 2, 0, 2)
        self.ac_panel_combo = QComboBox()
        for label, key in (("Magnitude (dB)", "mag_db"), ("Phase (°)", "phase"), ("Real", "real")):
            self.ac_panel_combo.addItem(label, key)
        self.ac_panel_combo.currentIndexChanged.connect(self._on_ac_panel_combo_changed)
        ac_pf.addRow("AC Plot Mode:", self.ac_panel_combo)
        self.ac_panel_box.setVisible(False)
        pv.addWidget(self.ac_panel_box)

        # Selected Signal info & statistics
        sig_hdr = QLabel("SELECTED SIGNAL")
        sig_hdr.setStyleSheet("color: #7c90ad; font-size: 10px; font-weight: bold; letter-spacing: 0.7px;")
        pv.addWidget(sig_hdr)
        self.prop_sig_lbl = QLabel("Select a signal in the tree or click a legend chip.")
        self.prop_sig_lbl.setWordWrap(True)
        self.prop_sig_lbl.setStyleSheet("color: #d9e1ec; font-weight: 600;")
        pv.addWidget(self.prop_sig_lbl)

        self.prop_table = QTableWidget(0, 2)
        self.prop_table.setHorizontalHeaderLabels(["Property", "Value"])
        self.prop_table.verticalHeader().setVisible(False)
        self.prop_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.prop_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.prop_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.prop_table.setMinimumHeight(95)
        self.prop_table.setMaximumHeight(165)
        pv.addWidget(self.prop_table)

        # Markers section (interactive point & line markers; hidden in DC OP table mode)
        self.markers_section = QWidget()
        mv = QVBoxLayout(self.markers_section)
        mv.setContentsMargins(0, 2, 0, 0)
        mv.setSpacing(5)
        mk_hdr = QLabel("MARKERS")
        mk_hdr.setStyleSheet("color: #7c90ad; font-size: 10px; font-weight: bold; letter-spacing: 0.7px;")
        mv.addWidget(mk_hdr)

        mk_btns = QHBoxLayout()
        mk_btns.setSpacing(3)
        for label, tip, fn in (
            ("+Pt", "Drop a point marker at view center", self._quick_add_point_marker),
            ("+V", "Drop a vertical line marker at view center", self._quick_add_vline_marker),
            ("+H", "Drop a horizontal line marker at view center", self._quick_add_hline_marker),
            ("Edit", "Edit selected marker label", self._rename_selected_marker),
            ("Del", "Delete selected marker", self._delete_selected_marker),
            ("Clear", "Remove all markers", self.canvas.clear_markers),
        ):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.setStyleSheet("padding: 3px 5px; font-size: 10px;")
            b.clicked.connect(fn)
            mk_btns.addWidget(b)
        mv.addLayout(mk_btns)

        self.marker_list = QListWidget()
        self.marker_list.setFont(QFont("Consolas", 8))
        self.marker_list.setMinimumHeight(88)
        self.marker_list.itemSelectionChanged.connect(self._on_marker_list_selected)
        self.marker_list.itemDoubleClicked.connect(lambda _: self._jump_selected_marker())
        mv.addWidget(self.marker_list, stretch=1)

        dt_form = QFormLayout()
        dt_form.setContentsMargins(0, 0, 0, 0)
        dt_form.setSpacing(4)
        self.mk_from_combo = QComboBox()
        self.mk_to_combo = QComboBox()
        self.mk_from_combo.currentIndexChanged.connect(self._update_marker_delta)
        self.mk_to_combo.currentIndexChanged.connect(self._update_marker_delta)
        self.mk_delta_lbl = QLabel("Δ: —")
        self.mk_delta_lbl.setFont(QFont("Consolas", 8))
        self.mk_delta_lbl.setStyleSheet("color: #4cc9f0;")
        dt_form.addRow("From", self.mk_from_combo)
        dt_form.addRow("To", self.mk_to_combo)
        dt_form.addRow("", self.mk_delta_lbl)
        mv.addLayout(dt_form)
        pv.addWidget(self.markers_section, stretch=1)
        self.prop_bottom_spacer = QWidget()
        self.prop_bottom_spacer.setVisible(False)
        pv.addWidget(self.prop_bottom_spacer, stretch=1)
        self.right_tabs.addTab(prop_tab, "Signal Properties")

        # Tab 2: Tools (preserves FFT & Edge/Value Search; adapts per simulation mode)
        tools_tab = QWidget()
        tv = QVBoxLayout(tools_tab)
        tv.setContentsMargins(6, 6, 6, 6)
        tv.setSpacing(8)

        self.fft_section = QWidget()
        fft_lay = QVBoxLayout(self.fft_section)
        fft_lay.setContentsMargins(0, 0, 0, 0)
        fft_hdr = QLabel("FFT SPECTRUM")
        fft_hdr.setStyleSheet("color: #7c90ad; font-size: 10px; font-weight: bold;")
        fft_lay.addWidget(fft_hdr)
        fft_row = QHBoxLayout()
        self.fft_combo = QComboBox()
        fft_btn = QPushButton("Compute FFT")
        fft_btn.clicked.connect(self._run_fft)
        fft_row.addWidget(self.fft_combo, stretch=1)
        fft_row.addWidget(fft_btn)
        fft_lay.addLayout(fft_row)
        tv.addWidget(self.fft_section)

        self.search_section = QWidget()
        sr_lay = QVBoxLayout(self.search_section)
        sr_lay.setContentsMargins(0, 0, 0, 0)
        sr_hdr = QLabel("EDGE && VALUE SEARCH")
        sr_hdr.setStyleSheet("color: #7c90ad; font-size: 10px; font-weight: bold;")
        sr_lay.addWidget(sr_hdr)
        sf = QFormLayout()
        sf.setContentsMargins(0, 0, 0, 0)
        self.search_sig_combo = QComboBox()
        self.search_edge_combo = QComboBox()
        self.search_edge_combo.addItems(["Any Edge", "Rising Edge", "Falling Edge"])
        edge_row = QHBoxLayout()
        prev_edge_btn = QPushButton("◀ Prev Edge")
        next_edge_btn = QPushButton("Next Edge ▶")
        prev_edge_btn.clicked.connect(lambda: self._run_edge_search("prev"))
        next_edge_btn.clicked.connect(lambda: self._run_edge_search("next"))
        edge_row.addWidget(prev_edge_btn)
        edge_row.addWidget(next_edge_btn)

        self.search_val_edit = QLineEdit()
        self.search_val_edit.setPlaceholderText("e.g. 0x3F, 63, 0b1010, 'A', X")
        val_row = QHBoxLayout()
        prev_val_btn = QPushButton("◀ Prev Val")
        next_val_btn = QPushButton("Next Val ▶")
        prev_val_btn.clicked.connect(lambda: self._run_value_search("prev"))
        next_val_btn.clicked.connect(lambda: self._run_value_search("next"))
        val_row.addWidget(prev_val_btn)
        val_row.addWidget(next_val_btn)

        self.search_status_lbl = QLabel("")
        self.search_status_lbl.setWordWrap(True)
        self.search_status_lbl.setStyleSheet("color: #8ea0b8; font-size: 10px;")
        sf.addRow("Signal", self.search_sig_combo)
        sf.addRow("Edge Type", self.search_edge_combo)
        sf.addRow(edge_row)
        sf.addRow("Value", self.search_val_edit)
        sf.addRow(val_row)
        sf.addRow(self.search_status_lbl)
        sr_lay.addLayout(sf)
        tv.addWidget(self.search_section)

        self.ac_readout_section = QWidget()
        ac_rl = QVBoxLayout(self.ac_readout_section)
        ac_rl.setContentsMargins(0, 0, 0, 0)
        ac_hdr = QLabel("AC READOUT")
        ac_hdr.setStyleSheet("color: #7c90ad; font-size: 10px; font-weight: bold;")
        ac_rl.addWidget(ac_hdr)
        self.ac_readout_lbl = QLabel("Load an AC sweep to inspect gain/phase.")
        self.ac_readout_lbl.setWordWrap(True)
        self.ac_readout_lbl.setFont(QFont("Consolas", 8))
        ac_rl.addWidget(self.ac_readout_lbl)
        self.ac_readout_section.setVisible(False)
        tv.addWidget(self.ac_readout_section)

        self.op_summary_section = QWidget()
        op_sl = QVBoxLayout(self.op_summary_section)
        op_sl.setContentsMargins(0, 0, 0, 0)
        op_hdr = QLabel("OPERATING POINT SUMMARY")
        op_hdr.setStyleSheet("color: #7c90ad; font-size: 10px; font-weight: bold;")
        op_sl.addWidget(op_hdr)
        self.op_summary_lbl = QLabel("No operating point loaded.")
        self.op_summary_lbl.setWordWrap(True)
        self.op_summary_lbl.setStyleSheet("color: #d9e1ec; font-size: 11px;")
        op_sl.addWidget(self.op_summary_lbl)
        self.op_summary_section.setVisible(False)
        tv.addWidget(self.op_summary_section)

        tv.addStretch(1)
        self.right_tabs.addTab(tools_tab, "Analysis Tools")

        self.meas_dock = QDockWidget("Signal Properties", self)
        self.meas_dock.setWidget(self.right_tabs)
        self.meas_dock.setMinimumWidth(295)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.meas_dock)

        # Bottom Dock: Math Expression Bar
        math_panel = QWidget()
        mh = QHBoxLayout(math_panel)
        self.math_edit = QLineEdit()
        self.math_edit.setPlaceholderText("e.g.  V(out) - V(in)   or   rms(V(out))   or   dB20(abs(V(out)))")
        self.math_edit.returnPressed.connect(self._eval_math)
        eval_btn = QPushButton("Evaluate / Add Trace")
        eval_btn.clicked.connect(self._eval_math)
        self.math_result = QLabel("")
        self.math_result.setFont(QFont("Consolas", 9))
        mh.addWidget(QLabel("Math:"))
        mh.addWidget(self.math_edit, stretch=1)
        mh.addWidget(eval_btn)
        mh.addWidget(self.math_result)
        math_panel.setToolTip(
            "Supports V(node), I(dev), +, -, *, /, ^, abs, mag, real, imag, phase, "
            "dB20, sqrt, log10, ln, rms, avg, mean, min, max, thd, freq, and SI suffixes (k, m, u, n, p, meg)"
        )

        self.math_dock = QDockWidget("Math Expression", self)
        self.math_dock.setWidget(math_panel)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.math_dock)

        self.window_menu.addAction(self.sig_dock.toggleViewAction())
        self.window_menu.addAction(self.meas_dock.toggleViewAction())
        self.window_menu.addAction(self.math_dock.toggleViewAction())
        self.window_menu.addSeparator()
        self.window_menu.addAction("Show All Panels", self._show_all_panels)

        sb = QStatusBar()
        self.coord_lbl = QLabel("")
        self.coord_lbl.setFont(QFont("Consolas", 9))
        self.coord_lbl.setStyleSheet("color: #9fb0c7; padding-right: 8px;")
        sb.addPermanentWidget(self.coord_lbl)
        self.setStatusBar(sb)
        self._sync_zoom_actions()
        self._sync_scrollbars()
        self._refresh_marker_ui()

    def _show_all_panels(self) -> None:
        for dock in (self.sig_dock, self.meas_dock, self.math_dock):
            dock.setVisible(True)
            dock.raise_()

    def _update_hover_readout(self, text: str) -> None:
        self.coord_lbl.setText(text)

    def _on_canvas_view_changed(self) -> None:
        self._sync_zoom_actions()
        self._sync_scrollbars()

    def _begin_sb_drag(self, axis: str) -> None:
        self.canvas._push_zoom_state()
        full_tx0, full_tx1, full_y0, full_y1 = self.canvas.full_bounds()
        if axis == "x":
            cur_tx0, cur_tx1 = self.canvas._tx(self.canvas.x_min), self.canvas._tx(self.canvas.x_max)
            self._sb_drag_x = (min(full_tx0, cur_tx0), max(full_tx1, cur_tx1), max(1e-30, cur_tx1 - cur_tx0))
        else:
            vis_y = max(1e-30, self.canvas.y_max - self.canvas.y_min)
            self._sb_drag_y = (min(full_y0, self.canvas.y_min), max(full_y1, self.canvas.y_max), vis_y)

    def _sync_scrollbars(self) -> None:
        if self._syncing_scrollbars:
            return
        self._syncing_scrollbars = True
        try:
            has_wf = self.canvas.wf is not None and self.canvas.wf.scale is not None
            full_tx0, full_tx1, full_y0, full_y1 = self.canvas.full_bounds()

            # Horizontal scrollbar
            cur_tx0, cur_tx1 = self.canvas._tx(self.canvas.x_min), self.canvas._tx(self.canvas.x_max)
            if self._sb_drag_x is not None:
                tot_tx0, tot_tx1, vis_x = self._sb_drag_x
            else:
                tot_tx0 = min(full_tx0, cur_tx0)
                tot_tx1 = max(full_tx1, cur_tx1)
                vis_x = max(1e-30, cur_tx1 - cur_tx0)
            tot_span_x = max(1e-30, tot_tx1 - tot_tx0)
            page_x = int(round(max(200, min(_SB_STEPS, _SB_STEPS * (vis_x / tot_span_x)))))
            max_x = max(0, _SB_STEPS - page_x)
            self.h_scroll.setRange(0, max_x)
            self.h_scroll.setPageStep(page_x)
            self.h_scroll.setSingleStep(max(1, page_x // 10))
            self.h_scroll.setEnabled(has_wf and max_x > 0)
            if max_x > 0 and (tot_span_x - vis_x) > 1e-30:
                frac_x = max(0.0, min(1.0, (cur_tx0 - tot_tx0) / (tot_span_x - vis_x)))
                self.h_scroll.setValue(int(round(frac_x * max_x)))
            else:
                self.h_scroll.setValue(0)

            # Vertical scrollbar (inverted: 0 = top / y_max, max = bottom / y_min)
            if self._sb_drag_y is not None:
                tot_y0, tot_y1, vis_y = self._sb_drag_y
            else:
                tot_y0 = min(full_y0, self.canvas.y_min)
                tot_y1 = max(full_y1, self.canvas.y_max)
                vis_y = max(1e-30, self.canvas.y_max - self.canvas.y_min)
            tot_span_y = max(1e-30, tot_y1 - tot_y0)
            page_y = int(round(max(200, min(_SB_STEPS, _SB_STEPS * (vis_y / tot_span_y)))))
            max_y = max(0, _SB_STEPS - page_y)
            self.v_scroll.setRange(0, max_y)
            self.v_scroll.setPageStep(page_y)
            self.v_scroll.setSingleStep(max(1, page_y // 10))
            self.v_scroll.setEnabled(has_wf and max_y > 0)
            if max_y > 0 and (tot_span_y - vis_y) > 1e-30:
                frac_y = max(0.0, min(1.0, (tot_y1 - self.canvas.y_max) / (tot_span_y - vis_y)))
                self.v_scroll.setValue(int(round(frac_y * max_y)))
            else:
                self.v_scroll.setValue(0)
        finally:
            self._syncing_scrollbars = False

    def _on_h_scroll(self, val: int) -> None:
        if self._syncing_scrollbars or not self.canvas.wf:
            return
        max_x = self.h_scroll.maximum()
        if max_x <= 0:
            return
        if self._sb_drag_x is not None:
            tot_tx0, tot_tx1, vis_x = self._sb_drag_x
        else:
            full_tx0, full_tx1, _fy0, _fy1 = self.canvas.full_bounds()
            cur_tx0, cur_tx1 = self.canvas._tx(self.canvas.x_min), self.canvas._tx(self.canvas.x_max)
            tot_tx0, tot_tx1 = min(full_tx0, cur_tx0), max(full_tx1, cur_tx1)
            vis_x = max(1e-30, cur_tx1 - cur_tx0)
        scrollable = max(0.0, (tot_tx1 - tot_tx0) - vis_x)
        new_tx0 = tot_tx0 + (val / max_x) * scrollable
        self.canvas.x_min = self.canvas._inv_tx(new_tx0)
        self.canvas.x_max = self.canvas._inv_tx(new_tx0 + vis_x)
        self.canvas.update()

    def _on_v_scroll(self, val: int) -> None:
        if self._syncing_scrollbars or not self.canvas.wf:
            return
        max_y = self.v_scroll.maximum()
        if max_y <= 0:
            return
        if self._sb_drag_y is not None:
            tot_y0, tot_y1, vis_y = self._sb_drag_y
        else:
            _fx0, _fx1, full_y0, full_y1 = self.canvas.full_bounds()
            tot_y0 = min(full_y0, self.canvas.y_min)
            tot_y1 = max(full_y1, self.canvas.y_max)
            vis_y = max(1e-30, self.canvas.y_max - self.canvas.y_min)
        scrollable = max(0.0, (tot_y1 - tot_y0) - vis_y)
        new_y_max = tot_y1 - (val / max_y) * scrollable
        self.canvas.y_max = new_y_max
        self.canvas.y_min = new_y_max - vis_y
        self.canvas.update()

    # ---- Loading & View Sessions ----

    def _open_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open MixSim Waveform", "", "MixSim Waveform (*.bin *.mxsw);;All Files (*)"
        )
        if path:
            self.load_file(path)

    def load_file(self, path: str | Path) -> None:
        p = Path(path).resolve()
        try:
            wf = load_mxsw(p)
        except Exception as exc:
            QMessageBox.critical(self, "Load Error", str(exc))
            return
        preserve = self._current_file is not None and p == self._current_file and bool(self.entries)
        saved_session = self.export_session_dict() if preserve else None

        self.wf = wf
        self._current_file = p
        if saved_session is not None:
            # Re-evaluate any previously added math traces against the new simulation data.
            self._math_exprs = []
            for expr in saved_session.get("math_traces", []):
                try:
                    self._add_math_trace(expr)
                except Exception:
                    pass
            self.apply_session_dict(saved_session, keep_missing=False)
        else:
            self._split_buses.clear()
            self._math_exprs.clear()
            self.canvas.clear_markers()
            self.entries = []
            self._populate_tree()
            self.canvas.set_waveform(wf, keep_view=False)
            self.log_x_act.setChecked(self.canvas.log_x)
            self._refresh_marker_ui()
        self._apply_mode_ui()
        n_pts = len(wf.scale.real) if wf.scale else max((len(t.real) for t in wf.analog), default=0)
        gl_tag = "OpenGL" if _USE_OPENGL else "SW"
        reloaded = " (kept view layout)" if preserve else ""
        self.statusBar().showMessage(
            f"Loaded {p.name} [{gl_tag}]{reloaded} | mode={self.canvas.analysis_mode.upper()} | "
            f"{n_pts:,} pts | {len(wf.analog)} analog, {len(wf.digital)} digital"
        )

    def plot_signals(self, signals: list[str], replace: bool = False) -> None:
        """Programmatic hook for GUI sync: show/add requested analog/digital signals."""
        if not self.wf or not signals:
            return
        wanted = {s.lower() for s in signals}
        wanted_resolved = {self.wf._resolve_alias(s).lower() for s in signals}
        targets = wanted | wanted_resolved
        present: set[str] = set()

        def _walk(items: list[WaveEntry]) -> None:
            for e in items:
                if e.kind == "group":
                    _walk(e.children)
                    continue
                hit = (
                    e.name.lower() in targets
                    or self.wf.aliases.get(e.name, "").lower() in targets
                    or self.wf._resolve_alias(e.name).lower() in targets
                )
                if hit:
                    e.visible = True
                    present.add(e.name.lower())
                    if e.name in self.wf.aliases:
                        present.add(self.wf.aliases[e.name].lower())
                elif replace:
                    e.visible = False

        _walk(self.entries)
        for s in signals:
            sl = s.lower()
            if sl in present:
                continue
            at = self.wf.find_analog(s)
            if at is not None and not at.is_scale and at.name.lower() not in present:
                self.entries.append(WaveEntry(kind="analog", name=at.name, visible=True))
                present.add(at.name.lower())
                continue
            dt = self.wf.find_digital(s)
            if dt is not None and dt.name.lower() not in present:
                self.entries.append(WaveEntry(kind="digital", name=dt.name, visible=True))
                present.add(dt.name.lower())
        self.canvas.set_entries(self.entries, self.wf)
        self._render_tree()

    def zoom_time_range(
        self,
        t_start: Optional[float] = None,
        t_end: Optional[float] = None,
        fit_all: bool = False,
    ) -> None:
        """Programmatic hook for GUI sync: zoom canvas X range or fit all."""
        if fit_all:
            self.canvas.fit_all()
            return
        if t_start is not None and t_end is not None and float(t_end) > float(t_start):
            self.canvas._push_zoom_state()
            self.canvas.x_min = float(t_start)
            self.canvas.x_max = float(t_end)
            self.canvas.view_changed.emit()
            self.canvas.update()

    def export_session_dict(self) -> dict:
        return {
            "version": 1,
            "source_file": str(self._current_file) if self._current_file else "",
            "entries": [e.to_dict() for e in self.entries],
            "split_buses": sorted(self._split_buses),
            "math_traces": list(self._math_exprs),
            "view": {
                "x_min": self.canvas.x_min,
                "x_max": self.canvas.x_max,
                "y_min": self.canvas.y_min,
                "y_max": self.canvas.y_max,
                "log_x": self.canvas.log_x,
                "ac_mode": self.canvas.ac_mode,
                "bus_radix": self.canvas.bus_radix,
            },
            "point_markers": [dict(m) for m in self.canvas.point_markers],
            "line_markers": [dict(m) for m in self.canvas.line_markers],
        }

    def apply_session_dict(self, data: dict, keep_missing: bool = False) -> None:
        if not self.wf:
            return
        self._split_buses = set(str(s) for s in data.get("split_buses", []))

        # Ensure math traces saved in the session exist on self.wf
        for expr in data.get("math_traces", []):
            if expr not in self._math_exprs:
                try:
                    self._add_math_trace(expr)
                except Exception:
                    pass

        def prune_missing(items: list[WaveEntry]) -> list[WaveEntry]:
            out: list[WaveEntry] = []
            for e in items:
                if e.kind == "group":
                    e.children = prune_missing(e.children)
                    out.append(e)
                elif e.kind == "divider":
                    out.append(e)
                elif e.kind == "analog":
                    tr = self.wf.find_analog(e.name)
                    if tr is not None and not tr.is_scale:
                        tr.visible = e.visible
                        if e.color:
                            tr.color = QColor(e.color)
                        out.append(e)
                    elif keep_missing:
                        out.append(e)
                elif e.kind == "digital":
                    tr = self.wf.find_digital(e.name)
                    if tr is not None:
                        tr.visible = e.visible
                        out.append(e)
                    elif keep_missing:
                        out.append(e)
                elif e.kind == "bus":
                    if e.custom:
                        valid_members = [m for m in e.members if self.wf.find_digital(m) is not None]
                        if valid_members:
                            e.members = valid_members
                            out.append(e)
                        elif keep_missing:
                            out.append(e)
                    else:
                        pairs = bus_member_pairs(e, self.wf)
                        if pairs:
                            out.append(e)
                        elif keep_missing:
                            out.append(e)
            return out

        loaded_entries = [WaveEntry.from_dict(d) for d in data.get("entries", [])]
        self.entries = prune_missing(loaded_entries) if loaded_entries else []

        # Append any signals present in wf but missing from the saved session.
        known_analog = {e.name for e in _iter_leaves(self.entries) if e.kind == "analog"}
        known_dig = {e.name for e in _iter_leaves(self.entries) if e.kind == "digital"}
        known_bus_members = {m for e in _iter_leaves(self.entries) if e.kind == "bus" and not e.custom for m in e.members}
        for e in _build_default_entries(
            self.wf,
            self.canvas.group_buses,
            self._split_buses,
            self.canvas.bus_radix,
            group_labeled_first=self.canvas.prefs.group_labeled_first,
        ):
            for leaf in _iter_leaves([e]):
                if leaf.kind == "analog" and leaf.name not in known_analog:
                    self.entries.append(leaf)
                    known_analog.add(leaf.name)
                elif leaf.kind == "bus" and not set(leaf.members).issubset(known_bus_members | known_dig):
                    self.entries.append(leaf)
                    known_bus_members.update(leaf.members)
                elif leaf.kind == "digital" and leaf.name not in known_dig and leaf.name not in known_bus_members:
                    self.entries.append(leaf)
                    known_dig.add(leaf.name)

        view = data.get("view", {})
        self.canvas.bus_radix = str(view.get("bus_radix", self.canvas.bus_radix))
        self.canvas.log_x = bool(view.get("log_x", self.canvas.log_x))
        self.canvas.ac_mode = str(view.get("ac_mode", self.canvas.ac_mode))
        self.log_x_act.setChecked(self.canvas.log_x)
        idx_ac = self.ac_combo.findData(self.canvas.ac_mode)
        if idx_ac >= 0:
            self.ac_combo.blockSignals(True)
            self.ac_combo.setCurrentIndex(idx_ac)
            self.ac_combo.blockSignals(False)
        self.radix_combo.blockSignals(True)
        self.radix_combo.setCurrentText(self.canvas.bus_radix)
        self.radix_combo.blockSignals(False)

        self.canvas.set_waveform(self.wf, keep_view=True)
        self.canvas.set_entries(self.entries, self.wf)
        if all(k in view for k in ("x_min", "x_max", "y_min", "y_max")):
            x0, x1 = float(view["x_min"]), float(view["x_max"])
            y0, y1 = float(view["y_min"]), float(view["y_max"])
            if x1 > x0 and y1 > y0:
                self.canvas.x_min, self.canvas.x_max = x0, x1
                self.canvas.y_min, self.canvas.y_max = y0, y1

        self.canvas.point_markers = [dict(m) for m in data.get("point_markers", []) if isinstance(m, dict)]
        self.canvas.line_markers = [dict(m) for m in data.get("line_markers", []) if isinstance(m, dict)]
        self.canvas.selected_marker_id = None
        if "a" in data.get("cursors", {}):
            self.snap_act.setChecked(bool(data["cursors"].get("snap", self.canvas.snap_markers)))

        self._render_tree()
        self._apply_mode_ui()
        self._refresh_marker_ui()
        self._refresh_properties_panel()
        self._sync_scrollbars()
        self.canvas.update()

    def _save_session_dialog(self) -> None:
        default_name = (self._current_file.stem + ".gtkw.json") if self._current_file else "session.gtkw.json"
        default_dir = str(self._current_file.parent) if self._current_file else ""
        path, _ = QFileDialog.getSaveFileName(
            self, "Save View Session", str(Path(default_dir) / default_name) if default_dir else default_name,
            "MixSim View Session (*.gtkw.json *.json)",
        )
        if not path:
            return
        try:
            Path(path).write_text(json.dumps(self.export_session_dict(), indent=2), encoding="utf-8")
            self.statusBar().showMessage(f"Saved view session: {Path(path).name}")
        except Exception as exc:
            QMessageBox.critical(self, "Save Session Error", str(exc))

    def _load_session_dialog(self) -> None:
        start_dir = str(self._current_file.parent) if self._current_file else ""
        path, _ = QFileDialog.getOpenFileName(
            self, "Load View Session", start_dir, "MixSim View Session (*.gtkw.json *.json);;All Files (*)"
        )
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception as exc:
            QMessageBox.critical(self, "Load Session Error", str(exc))
            return
        if not self.wf:
            src = data.get("source_file", "")
            if src and Path(src).is_file():
                self.load_file(src)
        self.apply_session_dict(data)
        self.statusBar().showMessage(f"Loaded view session: {Path(path).name}")

    def _reset_layout(self) -> None:
        if not self.wf:
            return
        self._split_buses.clear()
        self.entries = []
        self._populate_tree()
        self.canvas.fit_all(record_history=True)

    # ---- Signal Tree, Grouping, Dividers, Buses & Filtering ----

    def _populate_tree(self) -> None:
        if not self.wf:
            self.entries = []
            self._render_tree()
            return
        if not self.entries:
            self.entries = _build_default_entries(
                self.wf,
                self.canvas.group_buses,
                self._split_buses,
                self.canvas.bus_radix,
                group_labeled_first=self.canvas.prefs.group_labeled_first,
            )
        self.canvas.set_entries(self.entries, self.wf)
        self._render_tree()

    def _make_tree_item(self, entry: WaveEntry) -> QTreeWidgetItem:
        if entry.kind == "group":
            item = QTreeWidgetItem([entry.name, "Group", ""])
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsDragEnabled
                | Qt.ItemFlag.ItemIsDropEnabled
            )
            bold = QFont()
            bold.setBold(True)
            item.setFont(0, bold)
            item.setForeground(0, QColor("#9fb0c7"))
            item.setForeground(1, MUTED_TEXT_COLOR)
        elif entry.kind == "divider":
            label = entry.name if entry.name.strip() else "────────"
            item = QTreeWidgetItem([label, "Divider", ""])
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsDragEnabled
            )
            item.setForeground(0, MUTED_TEXT_COLOR)
            item.setForeground(1, MUTED_TEXT_COLOR)
        elif entry.kind == "bus":
            lbl = bus_label(entry, self.wf) if self.wf else entry.name
            item = QTreeWidgetItem([lbl, "", ""])
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsDragEnabled
            )
            item.setForeground(0, QColor(entry.color) if entry.color else QColor("#70e000"))
            item.setToolTip(0, f"Bus: {lbl} ({entry.radix})")
        elif entry.kind == "analog":
            item = QTreeWidgetItem([entry.name, "", ""])
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsDragEnabled
            )
            if entry.color:
                item.setForeground(0, QColor(entry.color))
            item.setToolTip(0, f"Analog trace: {entry.name}")
        else:
            item = QTreeWidgetItem([entry.name, "Bit", ""])
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsDragEnabled
            )
            if entry.color:
                item.setForeground(0, QColor(entry.color))
            item.setForeground(1, MUTED_TEXT_COLOR)
            item.setToolTip(0, f"Digital signal: {entry.name}")

        item.setCheckState(0, Qt.CheckState.Checked if entry.visible else Qt.CheckState.Unchecked)
        item.setData(0, Qt.ItemDataRole.UserRole, id(entry))
        self._item_to_entry[id(entry)] = entry
        return item

    def _entry_display_color(self, entry: WaveEntry) -> QColor:
        if entry.color:
            return QColor(entry.color)
        if entry.kind == "analog" and self.wf:
            tr = self.wf.find_analog(entry.name)
            if tr is not None:
                return tr.color
        return QColor("#70e000")

    def _attach_item_widgets(self, item: QTreeWidgetItem, entry: WaveEntry) -> None:
        if entry.kind in ("analog", "bus"):
            combo = QComboBox()
            combo.setObjectName("inlineStyle")
            combo.setFixedHeight(20)
            combo.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            choices = _ANALOG_SHORT_CHOICES if entry.kind == "analog" else _BUS_SHORT_CHOICES
            for key, label in choices:
                combo.addItem(label, key)
            idx = combo.findData(entry.radix)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            combo.setToolTip("Trace display style" if entry.kind == "analog" else "Bus display format")
            combo.currentIndexChanged.connect(
                lambda _i, e=entry, cb=combo: self._on_inline_style_changed(e, str(cb.currentData()))
            )
            self.trace_tree.setItemWidget(item, 1, combo)

        if entry.kind in ("analog", "bus", "digital"):
            col = self._entry_display_color(entry)
            btn = QPushButton()
            btn.setFixedSize(26, 15)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(f"Color: {col.name()} (click to change)")
            btn.setStyleSheet(
                f"QPushButton {{ background-color: {col.name()}; border: 1px solid #4a5970; "
                f"border-radius: 3px; padding: 0px; }}"
                f"QPushButton:hover {{ border-color: #eef4fb; }}"
            )
            btn.clicked.connect(lambda _=False, e=entry: self._pick_entry_color(e))
            wrap = QWidget()
            wl = QHBoxLayout(wrap)
            wl.setContentsMargins(0, 0, 0, 0)
            wl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            wl.addWidget(btn)
            self.trace_tree.setItemWidget(item, 2, wrap)

    def _on_inline_style_changed(self, entry: WaveEntry, radix: str) -> None:
        if not radix or entry.radix == radix:
            return
        entry.radix = radix
        self.canvas.update()
        self._refresh_properties_panel()

    def _set_all_visible(self, visible: bool) -> None:
        if not self.wf:
            return
        for e in _iter_leaves(self.entries):
            if e.kind == "divider":
                continue
            e.visible = visible
            if e.kind == "analog":
                tr = self.wf.find_analog(e.name)
                if tr is not None:
                    tr.visible = visible
            elif e.kind == "digital":
                tr = self.wf.find_digital(e.name)
                if tr is not None:
                    tr.visible = visible
        def set_groups(items: list[WaveEntry]) -> None:
            for g in items:
                if g.kind == "group":
                    g.visible = visible
                    set_groups(g.children)
        set_groups(self.entries)
        self._render_tree()
        self.canvas._fit_y()
        self.canvas.update()
        self._refresh_properties_panel()

    def _render_tree(self) -> None:
        self.trace_tree.blockSignals(True)
        self.trace_tree.clear()
        self._item_to_entry.clear()
        self.fft_combo.clear()
        self.search_sig_combo.clear()

        def populate(parent_item: Optional[QTreeWidgetItem], items: list[WaveEntry]) -> None:
            for e in items:
                it = self._make_tree_item(e)
                if parent_item is None:
                    self.trace_tree.addTopLevelItem(it)
                else:
                    parent_item.addChild(it)
                self._attach_item_widgets(it, e)
                if e.kind == "group":
                    populate(it, e.children)
                    it.setExpanded(not e.collapsed)
                elif e.kind == "analog":
                    self.fft_combo.addItem(e.name)
                    self.search_sig_combo.addItem(e.name, id(e))
                elif e.kind in ("digital", "bus"):
                    lbl = bus_label(e, self.wf) if (e.kind == "bus" and self.wf) else e.name
                    self.search_sig_combo.addItem(lbl, id(e))

        populate(None, self.entries)
        if self.canvas.highlighted_entry is not None and id(self.canvas.highlighted_entry) not in self._item_to_entry:
            self.canvas.set_highlighted_entry(None)
        elif self.canvas.highlighted_entry is not None:
            self._select_tree_entry(self.canvas.highlighted_entry)
        self.trace_tree.blockSignals(False)
        self._apply_signal_filter(self.filter_edit.text())

    def _on_tree_selection_changed(self) -> None:
        if self._syncing_highlight:
            return
        sel = self.trace_tree.selectedItems()
        entry = self._entry_for_item(sel[0]) if len(sel) == 1 else None
        if entry is not None and entry.kind not in ("analog", "bus", "digital"):
            entry = None
        self.canvas.set_highlighted_entry(entry, emit=False)

    def _select_tree_entry(self, entry: Optional[WaveEntry]) -> None:
        self._syncing_highlight = True
        try:
            self.trace_tree.clearSelection()
            if entry is None:
                return
            target_id = id(entry)

            def find_item(parent: Optional[QTreeWidgetItem]) -> Optional[QTreeWidgetItem]:
                count = parent.childCount() if parent is not None else self.trace_tree.topLevelItemCount()
                for i in range(count):
                    it = parent.child(i) if parent is not None else self.trace_tree.topLevelItem(i)
                    if it.data(0, Qt.ItemDataRole.UserRole) == target_id:
                        return it
                    found = find_item(it)
                    if found is not None:
                        return found
                return None

            item = find_item(None)
            if item is not None:
                item.setSelected(True)
                self.trace_tree.scrollToItem(item)
        finally:
            self._syncing_highlight = False

    def _on_canvas_highlight_changed(self, entry: Optional[WaveEntry]) -> None:
        self._select_tree_entry(entry)

    def _entry_for_item(self, item: QTreeWidgetItem) -> Optional[WaveEntry]:
        key = item.data(0, Qt.ItemDataRole.UserRole)
        return self._item_to_entry.get(key) if key is not None else None

    def _sync_entries_from_tree(self) -> None:
        if self.filter_edit.text().strip():
            # Avoid losing filtered-out items; render back cleanly.
            self._render_tree()
            return

        def read_children(parent_item: Optional[QTreeWidgetItem]) -> list[WaveEntry]:
            count = parent_item.childCount() if parent_item is not None else self.trace_tree.topLevelItemCount()
            out: list[WaveEntry] = []
            for i in range(count):
                it = parent_item.child(i) if parent_item is not None else self.trace_tree.topLevelItem(i)
                e = self._entry_for_item(it)
                if e is None:
                    continue
                if e.kind == "group":
                    e.children = read_children(it)
                out.append(e)
            return out

        self.entries = read_children(None)
        self.canvas.set_entries(self.entries, self.wf)
        # Re-render so inline Style/Color item widgets remain attached after drag-and-drop.
        self._render_tree()
        self._refresh_properties_panel()

    def _apply_signal_filter(self, pattern: str) -> None:
        q = pattern.strip()
        use_regex = self.regex_btn.isChecked()
        # Disable drag-drop while a filter hides rows so structure can never lose hidden signals.
        self.trace_tree.setDragEnabled(not bool(q))

        def visit(item: QTreeWidgetItem) -> bool:
            e = self._entry_for_item(item)
            if e is None:
                return False
            if e.kind == "group":
                any_child = False
                for i in range(item.childCount()):
                    if visit(item.child(i)):
                        any_child = True
                match_self = bool(q) and match_signal_filter(e.name, q, use_regex)
                show = (not q) or any_child or match_self
                item.setHidden(not show)
                if q and any_child:
                    item.setExpanded(True)
                return show
            if e.kind == "divider":
                show = (not q) or match_signal_filter(e.name, q, use_regex)
                item.setHidden(not show)
                return show
            name_to_match = bus_label(e, self.wf) if (e.kind == "bus" and self.wf) else e.name
            show = match_signal_filter(name_to_match, q, use_regex) or match_signal_filter(e.name, q, use_regex)
            item.setHidden(not show)
            return show

        for i in range(self.trace_tree.topLevelItemCount()):
            visit(self.trace_tree.topLevelItem(i))

    def _on_group_expanded(self, item: QTreeWidgetItem, collapsed: bool) -> None:
        if self.filter_edit.text().strip():
            return
        e = self._entry_for_item(item)
        if e and e.kind == "group":
            e.collapsed = collapsed
            self.canvas.update()
            self._refresh_properties_panel()

    def _on_trace_toggle(self, item: QTreeWidgetItem, _col: int) -> None:
        if not self.wf:
            return
        e = self._entry_for_item(item)
        if e is None:
            return
        checked = item.checkState(0) == Qt.CheckState.Checked
        e.visible = checked
        if e.kind == "analog":
            tr = self.wf.find_analog(e.name)
            if tr is not None:
                tr.visible = checked
        elif e.kind == "digital":
            tr = self.wf.find_digital(e.name)
            if tr is not None:
                tr.visible = checked
        self.canvas._fit_y()
        self.canvas.update()
        self._refresh_properties_panel()

    def _add_group(self) -> None:
        name, ok = QInputDialog.getText(self, "New Signal Group", "Group name:", text="Group")
        if not ok or not name.strip():
            return
        grp = WaveEntry(kind="group", name=name.strip(), collapsed=False, visible=True)
        selected = [self._entry_for_item(it) for it in self.trace_tree.selectedItems()]
        selected = [e for e in selected if e is not None and e is not grp]
        if selected:
            sel_ids = {id(e) for e in selected}

            def remove_selected(items: list[WaveEntry]) -> list[WaveEntry]:
                kept: list[WaveEntry] = []
                for e in items:
                    if id(e) in sel_ids:
                        continue
                    if e.kind == "group":
                        e.children = remove_selected(e.children)
                    kept.append(e)
                return kept

            self.entries = remove_selected(self.entries)
            grp.children = selected
        self.entries.append(grp)
        self.canvas.set_entries(self.entries, self.wf)
        self._render_tree()
        self._refresh_properties_panel()

    def _add_divider(self) -> None:
        label, ok = QInputDialog.getText(
            self, "Add Divider", "Comment label (leave blank for spacer line):", text=""
        )
        if not ok:
            return
        self.entries.append(WaveEntry(kind="divider", name=label.strip(), visible=True))
        self.canvas.set_entries(self.entries, self.wf)
        self._render_tree()

    def _replace_entry(self, target: WaveEntry, replacements: list[WaveEntry]) -> bool:
        def walk(items: list[WaveEntry]) -> bool:
            for i, e in enumerate(items):
                if e is target:
                    items[i : i + 1] = replacements
                    return True
                if e.kind == "group" and walk(e.children):
                    return True
            return False

        return walk(self.entries)

    def _combine_selected_signals(self) -> None:
        if not self.wf:
            return
        entries = [self._entry_for_item(it) for it in self.trace_tree.selectedItems()]
        bit_names: list[str] = []
        for e in entries:
            if e is None:
                continue
            if e.kind == "digital":
                bit_names.append(e.name)
            elif e.kind == "bus":
                bit_names.extend(e.members)
        if len(bit_names) < 2:
            QMessageBox.information(
                self, "Combine into Bus", "Select 2 or more digital signals in the list first (Ctrl+click)."
            )
            return
        bname, ok = QInputDialog.getText(self, "Combine into Bus", "Bus name (bits ordered MSB → LSB):", text="bus")
        if not ok or not bname.strip():
            return
        new_bus = WaveEntry(
            kind="bus",
            name=bname.strip(),
            members=bit_names,
            custom=True,
            reversed=False,
            radix=self.canvas.bus_radix,
            visible=True,
        )
        self.entries.append(new_bus)
        self.canvas.set_entries(self.entries, self.wf)
        self._render_tree()
        self._refresh_properties_panel()

    def _split_bus(self, entry: WaveEntry) -> None:
        if not entry.custom:
            self._split_buses.add(entry.name)
        children = [WaveEntry(kind="digital", name=m, visible=True) for m in entry.members]
        self._replace_entry(entry, children)
        self.canvas.set_entries(self.entries, self.wf)
        self._render_tree()
        self._refresh_properties_panel()

    def _slice_bus(self, entry: WaveEntry) -> None:
        if not self.wf or not entry.members:
            return
        dlg = _BitSliceDialog(entry.name, len(entry.members), self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        msb = dlg.msb_spin.value()
        lsb = dlg.lsb_spin.value()
        # entry.members is stored MSB-first: index 0 is highest bit.
        n = len(entry.members)
        if msb >= lsb:
            sliced = [entry.members[n - 1 - b] for b in range(msb, lsb - 1, -1)]
        else:
            sliced = [entry.members[n - 1 - b] for b in range(msb, lsb + 1)]
        new_bus = WaveEntry(
            kind="bus",
            name=dlg.name_edit.text().strip() or f"{entry.name}[{msb}:{lsb}]",
            members=sliced,
            custom=True,
            reversed=False,
            radix=entry.radix,
            visible=True,
        )
        self.entries.append(new_bus)
        self.canvas.set_entries(self.entries, self.wf)
        self._render_tree()
        self._refresh_properties_panel()

    def _reverse_bus(self, entry: WaveEntry) -> None:
        entry.members = list(reversed(entry.members))
        entry.reversed = not entry.reversed
        self._render_tree()
        self.canvas.update()
        self._refresh_properties_panel()

    def _pick_entry_color(self, entry: WaveEntry) -> None:
        init = QColor(entry.color) if entry.color else QColor("#4cc9f0")
        col = QColorDialog.getColor(init, self, f"Trace Color — {entry.name}")
        if not col.isValid():
            return
        entry.color = col.name()
        if entry.kind == "analog" and self.wf:
            tr = self.wf.find_analog(entry.name)
            if tr is not None:
                tr.color = col
        self._render_tree()
        self.canvas.update()

    def _on_tree_context_menu(self, pos) -> None:
        menu = QMenu(self)
        sel_items = self.trace_tree.selectedItems()
        item = self.trace_tree.itemAt(pos)
        entry = self._entry_for_item(item) if item else None

        if len(sel_items) >= 2:
            menu.addAction("Combine Selected into Bus...", self._combine_selected_signals)
            menu.addAction("Group Selected...", self._add_group)
            menu.addSeparator()

        if entry is not None:
            if entry.kind == "bus":
                fmt_menu = menu.addMenu("Display Format")
                for key, label in BUS_RADIX_CHOICES:
                    act = fmt_menu.addAction(label)
                    act.setCheckable(True)
                    act.setChecked(entry.radix == key)
                    act.triggered.connect(lambda _=False, e=entry, r=key: self._set_entry_radix(e, r))
                menu.addAction("Reverse Bit Order (MSB↔LSB)", lambda e=entry: self._reverse_bus(e))
                menu.addAction("Bit-Slice Bus...", lambda e=entry: self._slice_bus(e))
                menu.addAction("Split Bus into Bits", lambda e=entry: self._split_bus(e))
                menu.addAction("Trace Color...", lambda e=entry: self._pick_entry_color(e))
            elif entry.kind == "analog":
                fmt_menu = menu.addMenu("Display Style")
                for key, label in ANALOG_STYLE_CHOICES:
                    act = fmt_menu.addAction(label)
                    act.setCheckable(True)
                    act.setChecked(entry.radix == key)
                    act.triggered.connect(lambda _=False, e=entry, r=key: self._set_entry_radix(e, r))
                menu.addAction("Trace Color...", lambda e=entry: self._pick_entry_color(e))
            elif entry.kind == "digital":
                menu.addAction("Trace Color...", lambda e=entry: self._pick_entry_color(e))
            elif entry.kind == "group":
                menu.addAction("Rename Group...", lambda e=entry: self._rename_entry(e))
                menu.addAction("Ungroup", lambda e=entry: self._replace_entry(e, e.children) and self._render_and_refresh())
            elif entry.kind == "divider":
                menu.addAction("Edit Label...", lambda e=entry: self._rename_entry(e))
                menu.addAction("Remove Divider", lambda e=entry: self._replace_entry(e, []) and self._render_and_refresh())
            menu.addSeparator()

        menu.addAction("New Group...", self._add_group)
        menu.addAction("Add Divider...", self._add_divider)
        menu.exec(self.trace_tree.viewport().mapToGlobal(pos))

    def _render_and_refresh(self) -> None:
        self.canvas.set_entries(self.entries, self.wf)
        self._render_tree()
        self._refresh_properties_panel()

    def _rename_entry(self, entry: WaveEntry) -> None:
        name, ok = QInputDialog.getText(self, "Rename", "Name / label:", text=entry.name)
        if not ok:
            return
        entry.name = name.strip()
        self._render_and_refresh()

    def _set_entry_radix(self, entry: WaveEntry, radix: str) -> None:
        entry.radix = radix
        self._render_and_refresh()

    # ---- Toolbar Actions & Mode-Adaptive UI ----

    def _open_preferences(self) -> None:
        dlg = PreferencesDialog(self, on_apply=self.apply_preferences)
        dlg.exec()

    def apply_preferences(self, prefs: MixSimPreferences) -> None:
        self.canvas.prefs = prefs
        self.canvas.snap_markers = prefs.snap_to_edges
        self.canvas.show_marker_labels = prefs.show_marker_labels
        self.snap_act.setChecked(prefs.snap_to_edges)
        self.canvas.update()

    def _toggle_snap(self, checked: bool) -> None:
        self.canvas.snap_markers = checked

    def _toggle_log_x(self, checked: bool) -> None:
        self.canvas.log_x = checked
        self.canvas.fit_all(record_history=True)

    def _set_bus_radix(self, radix: str) -> None:
        self.canvas.bus_radix = radix
        selected_buses = [
            e
            for it in self.trace_tree.selectedItems()
            if (e := self._entry_for_item(it)) is not None and e.kind == "bus"
        ]
        targets = selected_buses if selected_buses else [e for e in _iter_leaves(self.entries) if e.kind == "bus"]
        for e in targets:
            e.radix = radix
        self._render_tree()
        self.canvas.update()
        self._refresh_properties_panel()

    def _on_ac_combo_changed(self, idx: int) -> None:
        mode = self.ac_combo.itemData(idx)
        if mode:
            self._set_ac_mode(str(mode))

    def _on_ac_panel_combo_changed(self, idx: int) -> None:
        mode = self.ac_panel_combo.itemData(idx)
        if mode:
            self._set_ac_mode(str(mode))

    def _set_ac_mode(self, mode: str) -> None:
        self.canvas.ac_mode = mode
        for cb in (self.ac_combo, self.ac_panel_combo):
            idx = cb.findData(mode)
            if idx >= 0 and cb.currentIndex() != idx:
                cb.blockSignals(True)
                cb.setCurrentIndex(idx)
                cb.blockSignals(False)
        self.canvas._fit_y()
        self.canvas.update()
        self._refresh_properties_panel()

    def _sync_zoom_actions(self) -> None:
        self.zoom_undo_act.setEnabled(self.canvas.can_zoom_undo())
        self.zoom_redo_act.setEnabled(self.canvas.can_zoom_redo())

    def _apply_mode_ui(self) -> None:
        """Adapt toolbar, central tabs, and right-side Signal Properties panel to simulation type."""
        mode = detect_analysis_mode(self.wf)
        self.canvas.analysis_mode = mode
        self.canvas.x_unit = x_unit_for_mode(self.wf, mode)
        has_buses = any(e.kind == "bus" for e in _iter_leaves(self.entries))

        self.bus_tb_act_lbl.setVisible(has_buses and mode != "op")
        self.bus_tb_act_cb.setVisible(has_buses and mode != "op")
        self.ac_tb_act_lbl.setVisible(mode == "ac")
        self.ac_tb_act_cb.setVisible(mode == "ac")
        self.ac_panel_box.setVisible(mode == "ac")

        self.fft_section.setVisible(mode == "tran" and bool(self.wf and self.wf.analog))
        self.search_section.setVisible(mode == "tran")
        self.ac_readout_section.setVisible(mode == "ac")
        self.op_summary_section.setVisible(mode == "op")

        self.tabs.setTabVisible(0, mode != "op")
        self.tabs.setTabVisible(1, mode == "tran")
        self.tabs.setTabVisible(2, mode == "op")
        self.math_dock.setVisible(mode != "op")
        self.markers_section.setVisible(mode != "op")
        self.prop_bottom_spacer.setVisible(mode == "op")
        for act in (
            self.box_zoom_act, self.pan_act, self.pt_marker_act, self.vline_act,
            self.hline_act, self.clear_markers_act, self.fit_act,
            self.zoom_undo_act, self.zoom_redo_act, self.snap_act, self.log_x_act,
        ):
            act.setVisible(mode != "op")

        badge_styles = {
            "tran": ("TRANSIENT", "#132a3e", "#4cc9f0", "#245172"),
            "ac": ("AC SWEEP", "#2a1e3e", "#c77dff", "#573b82"),
            "dc": ("DC SWEEP", "#1e3428", "#70e000", "#3a694c"),
            "op": ("DC OPERATING POINT", "#3b2c15", "#ffd166", "#7a5b24"),
        }
        title, bg, fg, bd = badge_styles.get(mode, badge_styles["tran"])
        self.mode_badge_lbl.setText(title)
        self.mode_badge_lbl.setStyleSheet(
            f"background-color: {bg}; color: {fg}; border: 1px solid {bd}; "
            "border-radius: 4px; padding: 3px 8px; font-weight: bold; font-size: 10px;"
        )

        if self.wf is not None:
            sc = self.wf.scale
            if mode == "op":
                self._populate_op_table()
                self.tabs.setCurrentWidget(self.op_tab)
                n_nodes = sum(1 for t in self.wf.analog if not t.is_scale)
                self.mode_info_lbl.setText(f"Steady-state DC bias solution · {n_nodes} node/branch value(s)")
                self.op_summary_lbl.setText(
                    f"Showing steady-state DC voltages and branch currents for {n_nodes} signal(s).\n"
                    "Use the filter box above the table or click 'Copy CSV' to export."
                )
            elif sc is not None and len(sc.real) > 0:
                self.mode_info_lbl.setText(
                    f"{len(sc.real):,} pts  ·  {format_eng(float(sc.real[0]), self.canvas.x_unit)} → "
                    f"{format_eng(float(sc.real[-1]), self.canvas.x_unit)}"
                )
                if self.tabs.currentWidget() is self.op_tab:
                    self.tabs.setCurrentWidget(self.wave_tab)
        else:
            self.mode_info_lbl.setText("No waveform loaded")
        self._refresh_properties_panel()

    def _populate_op_table(self) -> None:
        if not self.wf:
            self.op_table.setRowCount(0)
            return
        rows = [t for t in self.wf.analog if not t.is_scale and len(t.real) > 0]
        self.op_table.setSortingEnabled(False)
        self.op_table.setRowCount(len(rows))
        for r, tr in enumerate(rows):
            low = tr.name.lower()
            is_curr = low.startswith("i(") or low.endswith("#branch")
            kind = "Current" if is_curr else "Voltage"
            unit = "A" if is_curr else "V"
            val = float(tr.real[0])
            self.op_table.setItem(r, 0, QTableWidgetItem(tr.name))
            self.op_table.setItem(r, 1, QTableWidgetItem(kind))
            vi = QTableWidgetItem(format_eng(val, unit))
            vi.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.op_table.setItem(r, 2, vi)
            self.op_table.setItem(r, 3, QTableWidgetItem(unit))
        self.op_table.setSortingEnabled(True)
        self._filter_op_table(self.op_filter_edit.text())

    def _filter_op_table(self, query: str) -> None:
        q = query.strip().lower()
        for r in range(self.op_table.rowCount()):
            it = self.op_table.item(r, 0)
            match = (not q) or (it is not None and q in it.text().lower())
            self.op_table.setRowHidden(r, not match)

    def _copy_op_csv(self) -> None:
        lines = ["Signal,Type,Value,Unit"]
        for r in range(self.op_table.rowCount()):
            if self.op_table.isRowHidden(r):
                continue
            vals = [self.op_table.item(r, c).text() if self.op_table.item(r, c) else "" for c in range(4)]
            lines.append(",".join(vals))
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText("\n".join(lines))
        self.statusBar().showMessage(f"Copied {len(lines) - 1} operating point row(s) as CSV")

    # ---- Point & Line Markers ----

    def _on_markers_changed(self) -> None:
        self._refresh_marker_ui()
        self._refresh_properties_panel()

    def _quick_add_point_marker(self) -> None:
        cx = 0.5 * (self.canvas.x_min + self.canvas.x_max)
        cy = 0.5 * (self.canvas.y_min + self.canvas.y_max)
        tname = None
        hl = self.canvas.highlighted_entry
        if hl and hl.kind == "analog" and self.wf and self.wf.scale is not None:
            tr = self.wf.find_analog(hl.name)
            if tr is not None and len(tr.real) == len(self.wf.scale.real):
                tname = tr.name
                cy = float(np.interp(cx, self.wf.scale.real, self.canvas._trace_y(tr)))
        self.canvas.add_point_marker(cx, cy, trace=tname)

    def _quick_add_vline_marker(self) -> None:
        cx = 0.5 * (self.canvas.x_min + self.canvas.x_max)
        self.canvas.add_line_marker("v", cx)

    def _quick_add_hline_marker(self) -> None:
        cy = 0.5 * (self.canvas.y_min + self.canvas.y_max)
        self.canvas.add_line_marker("h", cy)

    def _selected_marker_id(self) -> Optional[str]:
        it = self.marker_list.currentItem()
        if it is not None:
            return str(it.data(Qt.ItemDataRole.UserRole))
        return self.canvas.selected_marker_id

    def _on_marker_list_selected(self) -> None:
        it = self.marker_list.currentItem()
        if it is not None:
            self.canvas.selected_marker_id = str(it.data(Qt.ItemDataRole.UserRole))
            self.canvas.update()

    def _jump_selected_marker(self) -> None:
        mid = self._selected_marker_id()
        kind, m = self.canvas.find_marker(mid)
        if m is None:
            return
        if kind == "point":
            self.canvas.center_on_time(m["x"])
        elif m["orientation"] == "v":
            self.canvas.center_on_time(m["value"])

    def _rename_selected_marker(self) -> None:
        mid = self._selected_marker_id()
        if mid:
            self.canvas._edit_marker_dialog(mid)

    def _delete_selected_marker(self) -> None:
        mid = self._selected_marker_id()
        if mid:
            self.canvas.delete_marker(mid)

    def _refresh_marker_ui(self) -> None:
        prev_from = self.mk_from_combo.currentData()
        prev_to = self.mk_to_combo.currentData()
        self.marker_list.blockSignals(True)
        self.marker_list.clear()
        self.mk_from_combo.blockSignals(True)
        self.mk_to_combo.blockSignals(True)
        self.mk_from_combo.clear()
        self.mk_to_combo.clear()

        xu = self.canvas.x_unit
        yu = self.canvas._y_unit()
        all_items: list[tuple[str, str]] = []
        for m in self.canvas.point_markers:
            note = f" ({m['note']})" if m.get("note") else ""
            tr = f" [{m['trace']}]" if m.get("trace") else ""
            txt = f"{m['label']}: ({format_eng(m['x'], xu)}, {format_eng(m['y'], yu)}){tr}{note}"
            li = QListWidgetItem(txt)
            li.setData(Qt.ItemDataRole.UserRole, m["id"])
            self.marker_list.addItem(li)
            if m["id"] == self.canvas.selected_marker_id:
                self.marker_list.setCurrentItem(li)
            all_items.append((m["label"], m["id"]))
        for m in self.canvas.line_markers:
            note = f" ({m['note']})" if m.get("note") else ""
            unit = xu if m["orientation"] == "v" else yu
            axis = "X" if m["orientation"] == "v" else "Y"
            txt = f"{m['label']}: {axis}={format_eng(m['value'], unit)}{note}"
            li = QListWidgetItem(txt)
            li.setData(Qt.ItemDataRole.UserRole, m["id"])
            self.marker_list.addItem(li)
            if m["id"] == self.canvas.selected_marker_id:
                self.marker_list.setCurrentItem(li)
            all_items.append((m["label"], m["id"]))

        for lbl, mid in all_items:
            self.mk_from_combo.addItem(lbl, mid)
            self.mk_to_combo.addItem(lbl, mid)

        if prev_from is not None and (idx := self.mk_from_combo.findData(prev_from)) >= 0:
            self.mk_from_combo.setCurrentIndex(idx)
        if prev_to is not None and (idx := self.mk_to_combo.findData(prev_to)) >= 0:
            self.mk_to_combo.setCurrentIndex(idx)
        if self.mk_to_combo.count() >= 2 and self.mk_to_combo.currentData() == self.mk_from_combo.currentData():
            self.mk_to_combo.setCurrentIndex(1 if self.mk_from_combo.currentIndex() == 0 else 0)

        self.marker_list.blockSignals(False)
        self.mk_from_combo.blockSignals(False)
        self.mk_to_combo.blockSignals(False)
        self._update_marker_delta()

    def _update_marker_delta(self) -> None:
        id0 = self.mk_from_combo.currentData()
        id1 = self.mk_to_combo.currentData()
        k0, m0 = self.canvas.find_marker(id0)
        k1, m1 = self.canvas.find_marker(id1)
        if m0 is None or m1 is None:
            self.mk_delta_lbl.setText("Δ: — (place 2 markers)")
            return
        xu = self.canvas.x_unit
        yu = self.canvas._y_unit()
        parts: list[str] = []
        x0 = m0["x"] if k0 == "point" else (m0["value"] if m0["orientation"] == "v" else None)
        x1 = m1["x"] if k1 == "point" else (m1["value"] if m1["orientation"] == "v" else None)
        y0 = m0["y"] if k0 == "point" else (m0["value"] if m0["orientation"] == "h" else None)
        y1 = m1["y"] if k1 == "point" else (m1["value"] if m1["orientation"] == "h" else None)
        if x0 is not None and x1 is not None:
            dx = x1 - x0
            inv = format_eng(1.0 / abs(dx), "Hz") if (dx != 0.0 and xu == "s") else ""
            parts.append(f"ΔX: {format_eng(dx, xu)}" + (f"  (1/ΔX: {inv})" if inv else ""))
        if y0 is not None and y1 is not None:
            parts.append(f"ΔY: {format_eng(y1 - y0, yu)}")
        self.mk_delta_lbl.setText("  |  ".join(parts) if parts else "Δ: —")

    # ---- Edge & Value Search ----

    def _selected_search_entry(self) -> Optional[WaveEntry]:
        key = self.search_sig_combo.currentData()
        return self._item_to_entry.get(key) if key is not None else None

    def _search_anchor_time(self) -> float:
        mid = self._selected_marker_id()
        kind, m = self.canvas.find_marker(mid)
        if m is not None:
            if kind == "point":
                return float(m["x"])
            if m["orientation"] == "v":
                return float(m["value"])
        return 0.5 * (self.canvas.x_min + self.canvas.x_max)

    def _apply_search_result(self, t: Optional[float], desc: str) -> None:
        if t is None:
            self.search_status_lbl.setText(f"No {desc} found.")
            return
        self.canvas.add_line_marker("v", t, note=desc)
        self.canvas.center_on_time(t)
        self.search_status_lbl.setText(f"Found {desc} at {format_eng(t, self.canvas.x_unit)}")

    def _run_edge_search(self, direction: str) -> None:
        if not self.wf:
            return
        entry = self._selected_search_entry()
        if entry is None:
            self.search_status_lbl.setText("Select a signal first.")
            return
        edge = ("any", "rising", "falling")[self.search_edge_combo.currentIndex()]
        t = find_edge_time(entry, self.wf, self._search_anchor_time(), direction=direction, edge=edge)
        self._apply_search_result(t, f"{direction} {edge} edge")

    def _run_value_search(self, direction: str) -> None:
        if not self.wf:
            return
        entry = self._selected_search_entry()
        if entry is None:
            self.search_status_lbl.setText("Select a digital signal or bus first.")
            return
        q = self.search_val_edit.text().strip()
        try:
            t = find_bus_value_time(entry, self.wf, q, self._search_anchor_time(), direction=direction)
        except Exception as exc:
            self.search_status_lbl.setText(f"Error: {exc}")
            return
        self._apply_search_result(t, f"value {q}")

    # ---- Signal Properties & Statistics Panel ----

    def _update_cursor_table(self, *_args) -> None:
        """Compatibility hook refreshing the Signal Properties panel."""
        self._refresh_properties_panel()

    def _refresh_properties_panel(self) -> None:
        mode = self.canvas.analysis_mode
        if not self.wf:
            self.prop_sig_lbl.setText("No waveform loaded.")
            self.prop_table.setRowCount(0)
            return

        # Pick highlighted/selected signal, or first visible analog/digital signal.
        entry = self.canvas.highlighted_entry
        if entry is None:
            sel = self.trace_tree.selectedItems()
            if len(sel) == 1:
                entry = self._entry_for_item(sel[0])
        if entry is None or entry.kind not in ("analog", "digital", "bus"):
            entry = next(
                (e for e in _iter_leaves(self.entries) if e.kind in ("analog", "digital", "bus") and e.visible),
                None,
            )

        rows: list[tuple[str, str]] = []
        if entry is None:
            self.prop_sig_lbl.setText("No visible signal selected.")
        elif entry.kind == "analog":
            tr = self.wf.find_analog(entry.name)
            self.prop_sig_lbl.setText(f"{entry.name}  (Analog)")
            if tr is not None and len(tr.real) > 0:
                ys = self.canvas._trace_y(tr)
                yu = self.canvas._y_unit()
                if mode == "op":
                    is_curr = tr.name.lower().startswith("i(") or tr.name.lower().endswith("#branch")
                    rows = [
                        ("Type", "Current" if is_curr else "Voltage"),
                        ("DC Value", format_eng(float(tr.real[0]), "A" if is_curr else "V")),
                    ]
                elif mode == "ac":
                    sc = self.wf.scale
                    peak_i = int(np.argmax(ys))
                    peak_v = float(ys[peak_i])
                    peak_f = float(sc.real[peak_i]) if (sc is not None and len(sc.real) == len(ys)) else 0.0
                    rows = [
                        ("Peak", f"{format_eng(peak_v, yu)}"),
                        ("Peak Freq", format_eng(peak_f, "Hz")),
                        ("Min", format_eng(float(np.min(ys)), yu)),
                        ("Samples", f"{len(ys):,}"),
                    ]
                    if sc is not None and len(sc.real) == len(ys) and self.canvas.ac_mode == "mag_db":
                        below = np.where(ys <= peak_v - 3.0)[0]
                        fc_txt = format_eng(float(sc.real[below[0]]), "Hz") if len(below) else "—"
                        rows.append(("−3 dB Freq", fc_txt))
                        self.ac_readout_lbl.setText(
                            f"Trace: {tr.name}\n"
                            f"Peak Gain: {peak_v:.2f} dB @ {format_eng(peak_f, 'Hz')}\n"
                            f"−3 dB Point: {fc_txt}"
                        )
                elif mode == "dc":
                    sc = self.wf.scale
                    rows = [
                        ("Start", format_eng(float(ys[0]))),
                        ("End", format_eng(float(ys[-1]))),
                        ("Min", format_eng(float(np.min(ys)))),
                        ("Max", format_eng(float(np.max(ys)))),
                    ]
                    if sc is not None and len(sc.real) == len(ys) and float(sc.real[-1]) != float(sc.real[0]):
                        slope = (float(ys[-1]) - float(ys[0])) / (float(sc.real[-1]) - float(sc.real[0]))
                        rows.append(("Avg Slope", format_eng(slope)))
                else:
                    vmin, vmax = float(np.min(ys)), float(np.max(ys))
                    vavg = float(np.mean(ys))
                    vrms = float(np.sqrt(np.mean(ys * ys)))
                    rows = [
                        ("Min", format_eng(vmin)),
                        ("Max", format_eng(vmax)),
                        ("Pk-Pk", format_eng(vmax - vmin)),
                        ("Mean", format_eng(vavg)),
                        ("RMS", format_eng(vrms)),
                        ("Samples", f"{len(ys):,}"),
                    ]
        elif entry.kind == "digital":
            tr = self.wf.find_digital(entry.name)
            self.prop_sig_lbl.setText(f"{entry.name}  (Digital)")
            if tr is not None:
                n_trans = max(0, len(tr.times) - 1)
                rows = [("Transitions", str(n_trans))]
                if len(tr.times) > 0:
                    rows.append(("First Event", format_eng(float(tr.times[0]), "s")))
                    rows.append(("Last Event", format_eng(float(tr.times[-1]), "s")))
        elif entry.kind == "bus":
            lbl = bus_label(entry, self.wf)
            self.prop_sig_lbl.setText(f"{lbl}  (Bus)")
            rows = [
                ("Width", f"{len(entry.members)} bits"),
                ("Format", entry.radix),
            ]

        self.prop_table.setRowCount(len(rows))
        for r, (k, v) in enumerate(rows):
            self.prop_table.setItem(r, 0, QTableWidgetItem(k))
            vi = QTableWidgetItem(v)
            vi.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.prop_table.setItem(r, 1, vi)

    def _run_fft(self) -> None:
        if not self.wf or not self.wf.scale:
            return
        name = self.fft_combo.currentText()
        tr = self.wf.find_analog(name)
        if not tr:
            return
        freqs, mag, f0, thd = compute_fft_np(self.wf.scale.real, tr.real)
        self.spectrum.set_spectrum(tr.name, freqs, mag, f0, thd)
        self.tabs.setCurrentWidget(self.spectrum)

    def _add_math_trace(self, expr: str) -> tuple[bool, float | str]:
        assert self.wf is not None
        is_scalar, val = eval_math_expr(expr, self.wf)
        if is_scalar:
            return True, float(val)
        arr = np.asarray(val)
        is_c = bool(np.iscomplexobj(arr))
        color = ACCENT_COLORS[len(self.wf.analog) % len(ACCENT_COLORS)]
        existing = self.wf.find_analog(expr)
        if existing is None:
            self.wf.analog.append(
                AnalogTraceData(
                    name=expr,
                    is_scale=False,
                    is_complex=is_c,
                    real=np.real(arr).astype(np.float64),
                    imag=np.imag(arr).astype(np.float64) if is_c else None,
                    color=color,
                    visible=True,
                )
            )
            self.entries.append(WaveEntry(kind="analog", name=expr, radix="linear", color=color.name(), visible=True))
        if expr not in self._math_exprs:
            self._math_exprs.append(expr)
        return False, expr

    def _eval_math(self) -> None:
        if not self.wf:
            return
        expr = self.math_edit.text().strip()
        if not expr:
            return
        try:
            is_scalar, result = self._add_math_trace(expr)
        except Exception as exc:
            self.math_result.setText(f"Error: {exc}")
            return
        if is_scalar:
            self.math_result.setText(f"= {result:.6g}")
            return
        self.math_result.setText(f"Added trace: {expr}")
        self._render_tree()
        self.canvas._fit_y()
        self.canvas.update()


_APP_ICON = Path(__file__).resolve().parent.parent / "img" / ("waveform.ico" if sys.platform == "win32" else "waveform.png")


def main() -> int:
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("mixsim.app")
    app = QApplication(sys.argv)
    if _APP_ICON.exists():
        app.setWindowIcon(QIcon(str(_APP_ICON)))
    init_file = sys.argv[1] if len(sys.argv) > 1 else None
    win = WaveformAnalyzerWindow(init_file)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
