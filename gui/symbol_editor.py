"""Interactive PyQt6 Symbol Designer & shared declarative vector primitive renderer."""

from __future__ import annotations

import copy
import json
import math
import sys
from pathlib import Path
from typing import Any, Callable, Optional

from PyQt6 import sip
from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QIcon,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
    QShortcut,
    QUndoCommand,
    QUndoStack,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGraphicsScene,
    QGraphicsView,
    QGroupBox,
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
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

_GUI_DIR = Path(__file__).resolve().parent
if str(_GUI_DIR) not in sys.path:
    sys.path.insert(0, str(_GUI_DIR))

from generic_library import (  # noqa: E402
    BRIDGE_PRESETS,
    CATEGORY_LABELS,
    CATEGORY_ORDER,
    SPICE_MODEL_TYPES,
    find_builtin_by_id,
    format_spice_model_card,
    generate_netlist_preview,
    get_engine_params_for_symbol,
    load_builtin_catalog,
    parse_spice_model_card,
)
from waveform_viewer import DARK_STYLESHEET  # noqa: E402
from workspace import (  # noqa: E402
    SPICE_EXTS,
    VERILOG_EXTS,
    Workspace,
    run_mixsim_tool,
    set_window_app_id,
)

ROOT = _GUI_DIR.parent
_APP_ICON = ROOT / "img" / ("schematic.ico" if sys.platform == "win32" else "schematic.png")
GRID = 10

_BG_CANVAS = QColor("#0d1218")
_GRID_MINOR = QColor("#17202b")
_GRID_MAJOR = QColor("#233245")
_SEL_COLOR = QColor("#ffd166")
_HANDLE_FILL = QColor("#4cc9f0")
_HANDLE_BORDER = QColor("#0d1218")
_BBOX_COLOR = QColor(124, 144, 173, 120)
_ROLE_COLORS = {
    "body": QColor("#d9e1ec"),
    "accent": QColor("#4cc9f0"),
    "muted": QColor("#7c90ad"),
    "pin": QColor("#d9e1ec"),
}
_FILL_COLORS = {
    "body": QColor("#1a2433"),
    "accent": QColor(76, 201, 240, 48),
}
_PIN_COLORS = {
    "analog": QColor("#56cfe1"),
    "digital": QColor("#80ed99"),
    "power": QColor("#ff6b6b"),
    "ground": QColor("#adb5bd"),
}


def _snap(val: float, grid: int = GRID) -> int:
    if grid <= 1:
        return int(round(val))
    return int(round(val / grid) * grid)


# ---------------------------------------------------------------------------
# Shared Declarative Vector Primitive Renderer (reused by schematic_editor.py)
# ---------------------------------------------------------------------------

def _substitute_tokens(text: str, tokens: Optional[dict[str, str]]) -> str:
    if not tokens or "{" not in text:
        return text
    out = text
    for k, v in tokens.items():
        out = out.replace("{" + k + "}", str(v))
    return out


def _stroke_pen(prim: dict[str, Any], color: QColor) -> QPen:
    style_name = str(prim.get("stroke_style", "solid"))
    style = {
        "solid": Qt.PenStyle.SolidLine,
        "dash": Qt.PenStyle.DashLine,
        "dot": Qt.PenStyle.DotLine,
    }.get(style_name, Qt.PenStyle.SolidLine)
    width = float(prim.get("stroke_width", 1.5))
    return QPen(color, width, style, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


def draw_symbol_primitives(
    p: QPainter,
    primitives: list[dict[str, Any]],
    pt_fn: Callable[[float, float], QPointF],
    base_color: Optional[QColor] = None,
    tokens: Optional[dict[str, str]] = None,
    highlight_index: Optional[int] = None,
    highlight_indices: Optional[set[int]] = None,
) -> None:
    """Render v1 symbol.schema.json primitives through arbitrary coordinate transform `pt_fn`."""
    hi = set(highlight_indices) if highlight_indices else set()
    if highlight_index is not None:
        hi.add(highlight_index)

    for idx, prim in enumerate(primitives):
        is_hi = idx in hi
        ptype = str(prim.get("type", "line"))
        role = str(prim.get("color_role", "body"))
        color = _SEL_COLOR if is_hi else (
            base_color if base_color is not None else _ROLE_COLORS.get(role, _ROLE_COLORS["body"])
        )
        pen = _stroke_pen(prim, color)
        if is_hi:
            pen.setWidthF(max(2.0, pen.widthF() + 0.8))
        p.setPen(pen)

        fill_name = str(prim.get("fill", "none"))
        if fill_name in _FILL_COLORS:
            p.setBrush(QBrush(_FILL_COLORS[fill_name]))
        else:
            p.setBrush(Qt.BrushStyle.NoBrush)

        if ptype == "line":
            p.drawLine(
                pt_fn(float(prim.get("x1", 0)), float(prim.get("y1", 0))),
                pt_fn(float(prim.get("x2", 0)), float(prim.get("y2", 0))),
            )
        elif ptype == "polyline":
            pts = prim.get("points", [])
            if pts:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPolyline(QPolygonF([pt_fn(float(q["x"]), float(q["y"])) for q in pts]))
        elif ptype == "polygon":
            pts = prim.get("points", [])
            if pts:
                p.drawPolygon(QPolygonF([pt_fn(float(q["x"]), float(q["y"])) for q in pts]))
        elif ptype == "rect":
            x = float(prim.get("x", 0))
            y = float(prim.get("y", 0))
            w = float(prim.get("w", 0))
            h = float(prim.get("h", 0))
            p.drawPolygon(QPolygonF([pt_fn(x, y), pt_fn(x + w, y), pt_fn(x + w, y + h), pt_fn(x, y + h)]))
        elif ptype in ("circle", "ellipse"):
            cx = float(prim.get("x", 0))
            cy = float(prim.get("y", 0))
            rx = float(prim.get("r", prim.get("rx", 10)))
            ry = float(prim.get("r", prim.get("ry", rx)))
            c = pt_fn(cx, cy)
            px = pt_fn(cx + rx, cy)
            py = pt_fn(cx, cy + ry)
            drx = math.hypot(px.x() - c.x(), px.y() - c.y())
            dry = math.hypot(py.x() - c.x(), py.y() - c.y())
            if abs(px.y() - c.y()) > abs(px.x() - c.x()):
                drx, dry = dry, drx
            p.drawEllipse(c, drx, dry)
        elif ptype == "arc":
            cx = float(prim.get("x", 0))
            cy = float(prim.get("y", 0))
            rx = float(prim.get("r", prim.get("rx", 10)))
            ry = float(prim.get("r", prim.get("ry", rx)))
            start_deg = float(prim.get("start_deg", 0))
            span_deg = float(prim.get("span_deg", 180))
            steps = max(8, int(abs(span_deg) / 8))
            pts_arc = []
            for i in range(steps + 1):
                ang = math.radians(start_deg + span_deg * i / steps)
                pts_arc.append(pt_fn(cx + rx * math.cos(ang), cy - ry * math.sin(ang)))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolyline(QPolygonF(pts_arc))
        elif ptype == "text":
            txt = _substitute_tokens(str(prim.get("text", "")), tokens)
            if not txt:
                continue
            fs = float(prim.get("font_size", 9))
            font = QFont("Consolas", max(6, int(round(fs))))
            p.setFont(font)
            fm = QFontMetricsF(font)
            lines = txt.split("\n")
            tw = max((fm.horizontalAdvance(ln) for ln in lines), default=8.0) + 6.0
            th = fm.lineSpacing() * len(lines) + 2.0
            pos = pt_fn(float(prim.get("x", 0)), float(prim.get("y", 0)))
            if is_hi:
                p.setPen(QPen(QColor(255, 209, 102, 160), 0.8, Qt.PenStyle.DashLine))
                p.setBrush(QBrush(QColor(255, 209, 102, 24)))
                p.drawRect(QRectF(pos.x() - tw * 0.5, pos.y() - th * 0.5, tw, th))
                p.setPen(color)
            p.drawText(
                QRectF(pos.x() - tw * 0.5, pos.y() - th * 0.5, tw, th),
                Qt.AlignmentFlag.AlignCenter,
                txt,
            )


def _measure_text_prim_box(prim: dict[str, Any], tokens: Optional[dict[str, str]] = None) -> tuple[float, float]:
    txt = _substitute_tokens(str(prim.get("text", "")), tokens) or "T"
    fs = float(prim.get("font_size", 9))
    font = QFont("Consolas", max(6, int(round(fs))))
    fm = QFontMetricsF(font)
    lines = txt.split("\n")
    tw = max((fm.horizontalAdvance(ln) for ln in lines), default=8.0) + 4.0
    th = fm.lineSpacing() * len(lines) + 2.0
    return (tw, th)


def symbol_primitives_bounds(
    primitives: list[dict[str, Any]],
    pins: Optional[list[dict[str, Any]]] = None,
) -> tuple[float, float, float, float]:
    """Compute tight (min_x, min_y, max_x, max_y) in local symbol coordinates."""
    xs: list[float] = []
    ys: list[float] = []

    def add(x: float, y: float) -> None:
        xs.append(float(x))
        ys.append(float(y))

    for prim in primitives:
        t = prim.get("type", "")
        if t == "line":
            add(prim.get("x1", 0), prim.get("y1", 0))
            add(prim.get("x2", 0), prim.get("y2", 0))
        elif t in ("polyline", "polygon"):
            for q in prim.get("points", []):
                add(q.get("x", 0), q.get("y", 0))
        elif t == "rect":
            x, y = float(prim.get("x", 0)), float(prim.get("y", 0))
            add(x, y)
            add(x + float(prim.get("w", 0)), y + float(prim.get("h", 0)))
        elif t in ("circle", "ellipse", "arc"):
            cx, cy = float(prim.get("x", 0)), float(prim.get("y", 0))
            rx = float(prim.get("r", prim.get("rx", 10)))
            ry = float(prim.get("r", prim.get("ry", rx)))
            add(cx - rx, cy - ry)
            add(cx + rx, cy + ry)
        elif t == "text":
            tx, ty = float(prim.get("x", 0)), float(prim.get("y", 0))
            tw = max(8.0, len(str(prim.get("text", ""))) * float(prim.get("font_size", 9)) * 0.35)
            th = max(6.0, float(prim.get("font_size", 9)) * 0.7)
            add(tx - tw, ty - th)
            add(tx + tw, ty + th)

    for pin in pins or []:
        add(pin.get("x", 0), pin.get("y", 0))

    if not xs:
        return (-30.0, -20.0, 30.0, 20.0)
    return (min(xs), min(ys), max(xs), max(ys))


def recompute_symbol_bbox(sym: dict[str, Any]) -> None:
    min_x, min_y, max_x, max_y = symbol_primitives_bounds(sym.get("primitives", []), sym.get("pins", []))
    sym["bbox"] = {
        "x": min_x,
        "y": min_y,
        "w": max(10.0, max_x - min_x),
        "h": max(10.0, max_y - min_y),
    }


def _line_prim(x1: float, y1: float, x2: float, y2: float, role: str = "pin", width: float = 1.5) -> dict[str, Any]:
    return {
        "type": "line",
        "x1": x1, "y1": y1, "x2": x2, "y2": y2,
        "stroke_width": width, "stroke_style": "solid", "color_role": role, "fill": "none",
    }


def _pin_dict(
    pid: str, name: str, x: int, y: int,
    orient: str, direction: str, domain: str,
    width: int = 1, msb: int = 0, lsb: int = 0,
    show_name: bool = True,
    show_pin_number: bool = False,
) -> dict[str, Any]:
    return {
        "id": pid,
        "name": name,
        "x": int(x),
        "y": int(y),
        "orientation": orient,
        "direction": direction,
        "domain": domain,
        "width": int(width),
        "msb": int(msb),
        "lsb": int(lsb),
        "show_name": bool(show_name),
        "show_pin_number": bool(show_pin_number),
    }


def _render_preview_icon(sym_dict: dict[str, Any], size: int = 38) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    prims = sym_dict.get("primitives", [])
    pins = sym_dict.get("pins", [])
    bmin_x, bmin_y, bmax_x, bmax_y = symbol_primitives_bounds(prims, pins)
    span = max(bmax_x - bmin_x, bmax_y - bmin_y, 1.0)
    scale = (size - 10.0) / span
    cx, cy = (bmin_x + bmax_x) * 0.5, (bmin_y + bmax_y) * 0.5
    pt_fn = lambda x, y: QPointF(size * 0.5 + (x - cx) * scale, size * 0.5 + (y - cy) * scale)  # noqa: E731
    if prims:
        draw_symbol_primitives(p, prims, pt_fn, base_color=QColor("#d9e1ec"))
    else:
        p.setPen(QPen(QColor("#d9e1ec"), 1.5))
        p.drawRect(8, 8, size - 16, size - 16)
    p.end()
    return QIcon(pm)


def _translate_prim(prim: dict[str, Any], dx: float, dy: float) -> None:
    t = prim.get("type", "")
    if t == "line":
        prim["x1"] = float(prim.get("x1", 0)) + dx
        prim["y1"] = float(prim.get("y1", 0)) + dy
        prim["x2"] = float(prim.get("x2", 0)) + dx
        prim["y2"] = float(prim.get("y2", 0)) + dy
    elif t in ("polyline", "polygon"):
        for q in prim.get("points", []):
            q["x"] = float(q.get("x", 0)) + dx
            q["y"] = float(q.get("y", 0)) + dy
    else:
        prim["x"] = float(prim.get("x", 0)) + dx
        prim["y"] = float(prim.get("y", 0)) + dy


def _transform_point(x: float, y: float, cx: float, cy: float, mode: str) -> tuple[float, float]:
    rx, ry = x - cx, y - cy
    if mode == "rot90":
        return (cx - ry, cy + rx)
    if mode == "rot180":
        return (cx - rx, cy - ry)
    if mode == "rot270":
        return (cx + ry, cy - rx)
    if mode == "flip_h":
        return (cx - rx, cy + ry)
    if mode == "flip_v":
        return (cx + rx, cy - ry)
    return (x, y)


def _transform_prim(prim: dict[str, Any], cx: float, cy: float, mode: str) -> None:
    t = prim.get("type", "")
    if t == "line":
        x1, y1 = _transform_point(float(prim.get("x1", 0)), float(prim.get("y1", 0)), cx, cy, mode)
        x2, y2 = _transform_point(float(prim.get("x2", 0)), float(prim.get("y2", 0)), cx, cy, mode)
        prim["x1"], prim["y1"], prim["x2"], prim["y2"] = x1, y1, x2, y2
    elif t in ("polyline", "polygon"):
        for q in prim.get("points", []):
            nx, ny = _transform_point(float(q.get("x", 0)), float(q.get("y", 0)), cx, cy, mode)
            q["x"], q["y"] = nx, ny
    elif t == "rect":
        x, y = float(prim.get("x", 0)), float(prim.get("y", 0))
        w, h = float(prim.get("w", 0)), float(prim.get("h", 0))
        c1 = _transform_point(x, y, cx, cy, mode)
        c2 = _transform_point(x + w, y + h, cx, cy, mode)
        prim["x"], prim["y"] = min(c1[0], c2[0]), min(c1[1], c2[1])
        prim["w"], prim["h"] = abs(c2[0] - c1[0]), abs(c2[1] - c1[1])
    elif t in ("circle", "ellipse", "arc"):
        nx, ny = _transform_point(float(prim.get("x", 0)), float(prim.get("y", 0)), cx, cy, mode)
        prim["x"], prim["y"] = nx, ny
        if t == "ellipse" and mode in ("rot90", "rot270"):
            rx = prim.get("rx", prim.get("r", 10))
            ry = prim.get("ry", prim.get("r", 10))
            prim["rx"], prim["ry"] = ry, rx
        if t == "arc":
            sd = float(prim.get("start_deg", 0))
            sp = float(prim.get("span_deg", 180))
            if mode == "rot90":
                prim["start_deg"] = (sd - 90) % 360
            elif mode == "rot180":
                prim["start_deg"] = (sd + 180) % 360
            elif mode == "rot270":
                prim["start_deg"] = (sd + 90) % 360
            elif mode == "flip_h":
                prim["start_deg"] = (180 - sd - sp) % 360
            elif mode == "flip_v":
                prim["start_deg"] = (-sd - sp) % 360
    elif t == "text":
        nx, ny = _transform_point(float(prim.get("x", 0)), float(prim.get("y", 0)), cx, cy, mode)
        prim["x"], prim["y"] = nx, ny


def _point_to_seg_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 <= 1e-9:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _hit_test_prim(prim: dict[str, Any], x: float, y: float, tol: float = 6.0) -> bool:
    t = prim.get("type", "")
    if t == "line":
        return _point_to_seg_dist(x, y, float(prim.get("x1", 0)), float(prim.get("y1", 0)), float(prim.get("x2", 0)), float(prim.get("y2", 0))) <= tol
    if t == "polyline":
        pts = prim.get("points", [])
        return any(
            _point_to_seg_dist(x, y, float(pts[i]["x"]), float(pts[i]["y"]), float(pts[i + 1]["x"]), float(pts[i + 1]["y"])) <= tol
            for i in range(len(pts) - 1)
        )
    if t == "polygon":
        pts = prim.get("points", [])
        if len(pts) < 2:
            return False
        if any(
            _point_to_seg_dist(
                x, y,
                float(pts[i]["x"]), float(pts[i]["y"]),
                float(pts[(i + 1) % len(pts)]["x"]), float(pts[(i + 1) % len(pts)]["y"]),
            ) <= tol
            for i in range(len(pts))
        ):
            return True
        poly = QPolygonF([QPointF(float(q["x"]), float(q["y"])) for q in pts])
        return poly.containsPoint(QPointF(x, y), Qt.FillRule.OddEvenFill)
    if t == "rect":
        rx, ry = float(prim.get("x", 0)), float(prim.get("y", 0))
        rw, rh = float(prim.get("w", 0)), float(prim.get("h", 0))
        x0, x1 = min(rx, rx + rw), max(rx, rx + rw)
        y0, y1 = min(ry, ry + rh), max(ry, ry + rh)
        return (x0 - tol) <= x <= (x1 + tol) and (y0 - tol) <= y <= (y1 + tol)
    if t in ("circle", "ellipse", "arc"):
        cx, cy = float(prim.get("x", 0)), float(prim.get("y", 0))
        rx = max(1.0, float(prim.get("r", prim.get("rx", 10))))
        ry = max(1.0, float(prim.get("r", prim.get("ry", rx))))
        norm = math.hypot((x - cx) / rx, (y - cy) / ry)
        if t == "circle" or t == "ellipse":
            return norm <= 1.0 + tol / min(rx, ry)
        return abs(norm - 1.0) <= max(0.25, tol / min(rx, ry))
    if t == "text":
        cx, cy = float(prim.get("x", 0)), float(prim.get("y", 0))
        tw, th = _measure_text_prim_box(prim)
        return (cx - tw * 0.5 - tol) <= x <= (cx + tw * 0.5 + tol) and (cy - th * 0.5 - tol) <= y <= (cy + th * 0.5 + tol)
    return False


def _prim_handles(prim: dict[str, Any]) -> list[tuple[str, float, float]]:
    """Return interactive drag handles [(handle_id, x, y), ...] for a primitive."""
    t = prim.get("type", "")
    if t == "line":
        return [
            ("p1", float(prim.get("x1", 0)), float(prim.get("y1", 0))),
            ("p2", float(prim.get("x2", 0)), float(prim.get("y2", 0))),
        ]
    if t == "rect":
        x, y = float(prim.get("x", 0)), float(prim.get("y", 0))
        w, h = float(prim.get("w", 0)), float(prim.get("h", 0))
        return [
            ("nw", x, y),
            ("ne", x + w, y),
            ("sw", x, y + h),
            ("se", x + w, y + h),
        ]
    if t == "circle":
        cx, cy = float(prim.get("x", 0)), float(prim.get("y", 0))
        r = float(prim.get("r", 10))
        return [("r", cx + r, cy)]
    if t == "ellipse":
        cx, cy = float(prim.get("x", 0)), float(prim.get("y", 0))
        rx = float(prim.get("rx", prim.get("r", 10)))
        ry = float(prim.get("ry", prim.get("r", 10)))
        return [("rx", cx + rx, cy), ("ry", cx, cy + ry)]
    if t == "arc":
        cx, cy = float(prim.get("x", 0)), float(prim.get("y", 0))
        r = float(prim.get("r", prim.get("rx", 10)))
        sd = float(prim.get("start_deg", 0))
        sp = float(prim.get("span_deg", 180))
        a1 = math.radians(sd)
        a2 = math.radians(sd + sp)
        return [
            ("start", cx + r * math.cos(a1), cy - r * math.sin(a1)),
            ("end", cx + r * math.cos(a2), cy - r * math.sin(a2)),
        ]
    if t in ("polyline", "polygon"):
        return [(f"v{i}", float(q["x"]), float(q["y"])) for i, q in enumerate(prim.get("points", []))]
    return []


def _apply_prim_handle_drag(prim: dict[str, Any], hid: str, sx: float, sy: float) -> None:
    t = prim.get("type", "")
    if t == "line":
        if hid == "p1":
            prim["x1"], prim["y1"] = sx, sy
        elif hid == "p2":
            prim["x2"], prim["y2"] = sx, sy
    elif t == "rect":
        x, y = float(prim.get("x", 0)), float(prim.get("y", 0))
        w, h = float(prim.get("w", 0)), float(prim.get("h", 0))
        x0, x1, y0, y1 = x, x + w, y, y + h
        if "w" in hid:
            x0 = sx
        if "e" in hid:
            x1 = sx
        if "n" in hid:
            y0 = sy
        if "s" in hid:
            y1 = sy
        prim["x"], prim["y"] = min(x0, x1), min(y0, y1)
        prim["w"], prim["h"] = max(2.0, abs(x1 - x0)), max(2.0, abs(y1 - y0))
    elif t == "circle" and hid == "r":
        cx, cy = float(prim.get("x", 0)), float(prim.get("y", 0))
        prim["r"] = max(2.0, math.hypot(sx - cx, sy - cy))
    elif t == "ellipse":
        cx, cy = float(prim.get("x", 0)), float(prim.get("y", 0))
        prim.pop("r", None)
        if hid == "rx":
            prim["rx"] = max(2.0, abs(sx - cx))
        elif hid == "ry":
            prim["ry"] = max(2.0, abs(sy - cy))
    elif t == "arc":
        cx, cy = float(prim.get("x", 0)), float(prim.get("y", 0))
        r = max(4.0, math.hypot(sx - cx, sy - cy))
        ang = math.degrees(math.atan2(-(sy - cy), sx - cx)) % 360.0
        prim["r"] = round(r, 1)
        if hid == "start":
            end_ang = (float(prim.get("start_deg", 0)) + float(prim.get("span_deg", 180))) % 360.0
            prim["start_deg"] = round(ang, 1)
            span = (end_ang - ang) % 360.0
            prim["span_deg"] = round(span if span > 1.0 else 360.0, 1)
        elif hid == "end":
            sd = float(prim.get("start_deg", 0)) % 360.0
            span = (ang - sd) % 360.0
            prim["span_deg"] = round(span if span > 1.0 else 360.0, 1)
    elif t in ("polyline", "polygon") and hid.startswith("v"):
        idx = int(hid[1:])
        pts = prim.get("points", [])
        if 0 <= idx < len(pts):
            pts[idx]["x"], pts[idx]["y"] = sx, sy


def _prim_summary(prim: dict[str, Any], idx: int) -> str:
    t = str(prim.get("type", "shape")).capitalize()
    if prim.get("type") == "text":
        return f"#{idx + 1} Text: \"{str(prim.get('text', ''))[:16]}\""
    if prim.get("type") == "line":
        return f"#{idx + 1} Line ({prim.get('x1', 0):g},{prim.get('y1', 0):g})→({prim.get('x2', 0):g},{prim.get('y2', 0):g})"
    if prim.get("type") == "rect":
        return f"#{idx + 1} Rect {prim.get('w', 0):g}×{prim.get('h', 0):g}"
    if prim.get("type") in ("circle", "arc"):
        return f"#{idx + 1} {t} r={prim.get('r', 0):g}"
    if prim.get("type") in ("polyline", "polygon"):
        return f"#{idx + 1} {t} ({len(prim.get('points', []))} pts)"
    return f"#{idx + 1} {t}"


def make_symbol_template(kind: str, sym_id: str = "", name: str = "") -> dict[str, Any]:
    """Return a valid v1 symbol.schema.json dictionary for common EDA shapes."""
    if kind == "opamp":
        sid = sym_id or "ws:opamp:custom_opamp"
        sname = name or "Custom Op-Amp"
        return {
            "schema_version": 1,
            "id": sid,
            "name": sname,
            "base_symbol_id": "builtin:analog_ic:OPAMP",
            "category": "opamp",
            "description": "Operational amplifier symbol.",
            "tags": ["opamp", "analog"],
            "ref_prefix": "U",
            "domain": "analog",
            "backend": "ngspice_subckt",
            "origin": {"x": 0, "y": 0},
            "bbox": {"x": -40, "y": -30, "w": 80, "h": 60},
            "allow_rotate": True,
            "allow_mirror": True,
            "primitives": [
                {
                    "type": "polygon",
                    "points": [{"x": -30, "y": -30}, {"x": -30, "y": 30}, {"x": 30, "y": 0}],
                    "stroke_width": 2.0, "stroke_style": "solid", "color_role": "body", "fill": "body",
                },
                _line_prim(-40, -10, -30, -10),
                _line_prim(-40, 10, -30, 10),
                _line_prim(30, 0, 40, 0),
                _line_prim(0, -30, 0, -15),
                _line_prim(0, 15, 0, 30),
                {"type": "text", "x": -22, "y": -10, "text": "+", "stroke_width": 1.0, "stroke_style": "solid", "color_role": "accent", "fill": "none", "font_size": 10},
                {"type": "text", "x": -22, "y": 10, "text": "-", "stroke_width": 1.0, "stroke_style": "solid", "color_role": "accent", "fill": "none", "font_size": 10},
                {"type": "text", "x": -18, "y": -40, "text": "{REF}", "stroke_width": 1.0, "stroke_style": "solid", "color_role": "accent", "fill": "none", "font_size": 9},
            ],
            "pins": [
                _pin_dict("IN+", "+", -40, -10, "left", "input", "analog", show_name=False),
                _pin_dict("IN-", "-", -40, 10, "left", "input", "analog", show_name=False),
                _pin_dict("VCC+", "V+", 0, -30, "top", "power", "analog"),
                _pin_dict("VCC-", "V-", 0, 30, "bottom", "power", "analog"),
                _pin_dict("OUT", "OUT", 40, 0, "right", "output", "analog", show_name=False),
            ],
            "params": [],
            "binding": {
                "kind": "ngspice_subckt",
                "subckt_name": "CUSTOM_OPAMP",
                "inline_subckt": ".subckt CUSTOM_OPAMP IN+ IN- VCC+ VCC- OUT\nE1 OUT 0 IN+ IN- 1e5\n.ends CUSTOM_OPAMP",
                "pin_order": ["IN+", "IN-", "VCC+", "VCC-", "OUT"],
                "default_params": {},
            },
        }
    if kind == "logic_block":
        sid = sym_id or "ws:rtl:custom_logic"
        sname = name or "Custom Logic Block"
        return {
            "schema_version": 1,
            "id": sid,
            "name": sname,
            "base_symbol_id": "builtin:digital:VERILOG",
            "category": "rtl",
            "description": "Custom Verilog/SystemVerilog digital block.",
            "tags": ["verilog", "digital"],
            "ref_prefix": "U",
            "domain": "digital",
            "backend": "verilator_dcosim",
            "origin": {"x": 0, "y": 0},
            "bbox": {"x": -40, "y": -30, "w": 80, "h": 60},
            "allow_rotate": True,
            "allow_mirror": False,
            "primitives": [
                {"type": "rect", "x": -30, "y": -30, "w": 60, "h": 60, "stroke_width": 2.0, "stroke_style": "solid", "color_role": "body", "fill": "body"},
                _line_prim(-40, -10, -30, -10),
                _line_prim(-40, 10, -30, 10),
                _line_prim(30, 0, 40, 0),
                {"type": "text", "x": 0, "y": -42, "text": "{REF}", "stroke_width": 1.0, "stroke_style": "solid", "color_role": "accent", "fill": "none", "font_size": 9},
            ],
            "pins": [
                _pin_dict("clk", "clk", -40, -10, "left", "input", "digital"),
                _pin_dict("in0", "in0", -40, 10, "left", "input", "digital"),
                _pin_dict("q", "q", 40, 0, "right", "output", "digital"),
            ],
            "params": [],
            "binding": {
                "kind": "verilator_dcosim",
                "top_module": "custom_logic",
                "inline_source": "module custom_logic(input logic clk, input logic in0, output logic q);\n  always_ff @(posedge clk) q <= in0;\nendmodule\n",
                "port_map": [
                    {"pin_id": "clk", "port_name": "clk", "msb": 0, "lsb": 0},
                    {"pin_id": "in0", "port_name": "in0", "msb": 0, "lsb": 0},
                    {"pin_id": "q", "port_name": "q", "msb": 0, "lsb": 0},
                ],
                "module_params": {},
                "clk_hint_hz": 0.0,
            },
        }
    if kind == "passive_2pin":
        sid = sym_id or "ws:passive:custom_2pin"
        sname = name or "Custom 2-Pin Part"
        return {
            "schema_version": 1,
            "id": sid,
            "name": sname,
            "base_symbol_id": "builtin:passive:R",
            "category": "passive",
            "description": "Two-terminal analog symbol.",
            "tags": ["analog", "passive"],
            "ref_prefix": "R",
            "domain": "analog",
            "backend": "ngspice_primitive",
            "origin": {"x": 0, "y": 0},
            "bbox": {"x": -30, "y": -10, "w": 60, "h": 20},
            "allow_rotate": True,
            "allow_mirror": True,
            "primitives": [
                _line_prim(-30, 0, -15, 0),
                {"type": "rect", "x": -15, "y": -8, "w": 30, "h": 16, "stroke_width": 1.8, "stroke_style": "solid", "color_role": "body", "fill": "none"},
                _line_prim(15, 0, 30, 0),
                {"type": "text", "x": 0, "y": -18, "text": "{REF}", "stroke_width": 1.0, "stroke_style": "solid", "color_role": "accent", "fill": "none", "font_size": 9},
            ],
            "pins": [
                _pin_dict("1", "1", -30, 0, "left", "passive", "analog", show_name=False),
                _pin_dict("2", "2", 30, 0, "right", "passive", "analog", show_name=False),
            ],
            "params": [
                {"name": "value", "type": "string", "default": "1k", "unit": "Ohm", "description": "Nominal resistance", "show_on_schematic": True},
            ],
            "binding": {
                "kind": "ngspice_primitive",
                "card_template": "{REF} {PIN:1} {PIN:2} {VALUE} {PARAMS}",
            },
        }
    sid = sym_id or "ws:ic:custom_ic"
    sname = name or "Custom IC"
    return {
        "schema_version": 1,
        "id": sid,
        "name": sname,
        "category": "ic",
        "description": "Generic multi-pin IC package.",
        "tags": ["ic"],
        "ref_prefix": "U",
        "domain": "analog",
        "backend": "ngspice_subckt",
        "origin": {"x": 0, "y": 0},
        "bbox": {"x": -40, "y": -30, "w": 80, "h": 60},
        "allow_rotate": True,
        "allow_mirror": True,
        "primitives": [
            {"type": "rect", "x": -30, "y": -30, "w": 60, "h": 60, "stroke_width": 2.0, "stroke_style": "solid", "color_role": "body", "fill": "body"},
            _line_prim(-40, -10, -30, -10),
            _line_prim(-40, 10, -30, 10),
            _line_prim(30, -10, 40, -10),
            _line_prim(30, 10, 40, 10),
            {"type": "text", "x": 0, "y": -42, "text": "{REF}", "stroke_width": 1.0, "stroke_style": "solid", "color_role": "accent", "fill": "none", "font_size": 9},
        ],
        "pins": [
            _pin_dict("1", "IN1", -40, -10, "left", "input", "analog"),
            _pin_dict("2", "IN2", -40, 10, "left", "input", "analog"),
            _pin_dict("3", "OUT1", 40, -10, "right", "output", "analog"),
            _pin_dict("4", "OUT2", 40, 10, "right", "output", "analog"),
        ],
        "params": [],
        "binding": {
            "kind": "ngspice_subckt",
            "subckt_name": "CUSTOM_IC",
            "inline_subckt": ".subckt CUSTOM_IC 1 2 3 4\nR1 1 3 1k\nR2 2 4 1k\n.ends CUSTOM_IC",
            "pin_order": ["1", "2", "3", "4"],
            "default_params": {},
        },
    }


def _check_pin_mapping(sym: dict[str, Any]) -> tuple[bool, str]:
    pin_ids = [str(p.get("id", "")) for p in sym.get("pins", [])]
    pin_set = set(pin_ids)
    backend = str(sym.get("backend", ""))
    binding = sym.get("binding", {})
    if backend == "ngspice_subckt":
        order = [str(x) for x in binding.get("pin_order", [])]
        if not order:
            return False, "Pin mapping: pin_order is empty."
        missing = [pid for pid in order if pid not in pin_set]
        unmapped = [pid for pid in pin_ids if pid not in order]
        if missing:
            return False, f"Pin mapping error: pin_order references unknown pin(s): {', '.join(missing)}"
        if unmapped:
            return False, f"Pin mapping warning: unmapped pin(s) not in pin_order: {', '.join(unmapped)}"
        return True, f"Pin mapping OK ({len(order)} subckt ports mapped)."
    if backend == "verilator_dcosim":
        pmap = binding.get("port_map", [])
        mapped_ids = [str(m.get("pin_id", "")) for m in pmap]
        missing = [pid for pid in mapped_ids if pid not in pin_set]
        unmapped = [pid for pid in pin_ids if pid not in mapped_ids]
        if not pmap:
            return False, "Port mapping: port_map is empty."
        if missing:
            return False, f"Port mapping error: port_map references unknown pin(s): {', '.join(missing)}"
        if unmapped:
            return False, f"Port mapping warning: unmapped pin(s) not in port_map: {', '.join(unmapped)}"
        return True, f"Port mapping OK ({len(pmap)} Verilog ports mapped)."
    return True, f"{len(pin_ids)} pin(s) defined for {backend}."


# ---------------------------------------------------------------------------
# Dialogs: Generic Base Component Picker & Engine Parameter Picker
# ---------------------------------------------------------------------------

class BaseComponentDialog(QDialog):
    """Searchable picker for deriving a custom symbol from any built-in generic component."""

    def __init__(self, current_base_id: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Select Base Generic Component")
        self.resize(700, 520)
        self.setStyleSheet(DARK_STYLESHEET)
        self._catalog = load_builtin_catalog()
        self.selected_symbol: Optional[dict[str, Any]] = None

        lay = QVBoxLayout(self)
        intro = QLabel(
            "Choose a built-in generic electrical or electronic component as the base for your symbol. "
            "You can inherit its simulation binding/parameters while keeping or replacing your drawing."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #9fb0c7;")
        lay.addWidget(intro)

        frow = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search by name, ID, or tag (e.g. zener, opamp, pmos, dff)...")
        self.search_edit.setClearButtonEnabled(True)
        self.cat_combo = QComboBox()
        self.cat_combo.addItem("All Categories", "")
        for key, label in CATEGORY_ORDER:
            self.cat_combo.addItem(label.title(), key)
        frow.addWidget(self.search_edit, stretch=1)
        frow.addWidget(self.cat_combo)
        lay.addLayout(frow)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.list_widget = QListWidget()
        self.list_widget.setIconSize(QSize(34, 34))
        self.detail_box = QPlainTextEdit()
        self.detail_box.setReadOnly(True)
        self.detail_box.setFont(QFont("Consolas", 9))
        split.addWidget(self.list_widget)
        split.addWidget(self.detail_box)
        split.setSizes([380, 290])
        lay.addWidget(split, stretch=1)

        opt_row = QHBoxLayout()
        self.copy_shape_chk = QCheckBox("Replace drawing & pins with base shape")
        self.copy_shape_chk.setChecked(True)
        self.copy_binding_chk = QCheckBox("Import simulation backend & default parameters")
        self.copy_binding_chk.setChecked(True)
        opt_row.addWidget(self.copy_shape_chk)
        opt_row.addWidget(self.copy_binding_chk)
        opt_row.addStretch(1)
        lay.addLayout(opt_row)

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        self.search_edit.textChanged.connect(self._populate)
        self.cat_combo.currentIndexChanged.connect(self._populate)
        self.list_widget.currentItemChanged.connect(self._on_selected)
        self.list_widget.itemDoubleClicked.connect(lambda _it: self.accept())

        self._populate()
        if current_base_id:
            for i in range(self.list_widget.count()):
                it = self.list_widget.item(i)
                sym = it.data(Qt.ItemDataRole.UserRole)
                if sym and sym.get("id") == current_base_id:
                    self.list_widget.setCurrentRow(i)
                    break

    def _populate(self) -> None:
        q = self.search_edit.text().strip().lower()
        cat = str(self.cat_combo.currentData() or "")
        self.list_widget.clear()
        for sym in self._catalog:
            if cat and sym.get("category") != cat:
                continue
            hay = " ".join([
                str(sym.get("id", "")),
                str(sym.get("name", "")),
                str(sym.get("category", "")),
                str(sym.get("description", "")),
                " ".join(str(t) for t in sym.get("tags", [])),
            ]).lower()
            if q and q not in hay:
                continue
            cat_name = CATEGORY_LABELS.get(str(sym.get("category", "")), str(sym.get("category", "")).upper())
            it = QListWidgetItem(
                _render_preview_icon(sym, 34),
                f"{sym.get('name', sym.get('id'))}   [{cat_name}]",
            )
            it.setData(Qt.ItemDataRole.UserRole, sym)
            self.list_widget.addItem(it)
        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)

    def _on_selected(self, item: Optional[QListWidgetItem]) -> None:
        if item is None:
            self.selected_symbol = None
            self.detail_box.clear()
            return
        sym = item.data(Qt.ItemDataRole.UserRole)
        self.selected_symbol = sym
        params_txt = "\n".join(
            f"  - {pr.get('name')}: {pr.get('default', '')} {pr.get('unit', '')}  ({pr.get('description', '')})"
            for pr in sym.get("params", [])
        ) or "  (none)"
        self.detail_box.setPlainText(
            f"Name:     {sym.get('name')}\n"
            f"ID:       {sym.get('id')}\n"
            f"Domain:   {sym.get('domain')}\n"
            f"Backend:  {sym.get('backend')}\n"
            f"Prefix:   {sym.get('ref_prefix')}\n"
            f"Pins:     {len(sym.get('pins', []))}\n\n"
            f"{sym.get('description', '')}\n\n"
            f"Parameters:\n{params_txt}\n\n"
            f"Engine Preview:\n{generate_netlist_preview(sym)}"
        )


class EngineParamPickerDialog(QDialog):
    """Add supported ngspice / Verilator parameters for the current symbol type."""

    def __init__(self, sym: dict[str, Any], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add Engine Parameter (ngspice / Verilator)")
        self.resize(560, 420)
        self.setStyleSheet(DARK_STYLESHEET)
        self._candidates = get_engine_params_for_symbol(sym)
        self.selected_params: list[dict[str, Any]] = []

        lay = QVBoxLayout(self)
        existing = {str(p.get("name", "")).lower() for p in sym.get("params", [])}
        info = QLabel("Select one or more parameters supported by this component's simulation backend:")
        info.setWordWrap(True)
        info.setStyleSheet("color: #9fb0c7;")
        lay.addWidget(info)

        self.tbl = QTableWidget(0, 4)
        self.tbl.setHorizontalHeaderLabels(["Name", "Default", "Unit", "Description"])
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        for pr in self._candidates:
            r = self.tbl.rowCount()
            self.tbl.insertRow(r)
            nm = str(pr.get("name", ""))
            tag = f"{nm} (added)" if nm.lower() in existing else nm
            it0 = QTableWidgetItem(tag)
            it0.setData(Qt.ItemDataRole.UserRole, pr)
            self.tbl.setItem(r, 0, it0)
            self.tbl.setItem(r, 1, QTableWidgetItem(str(pr.get("default", ""))))
            self.tbl.setItem(r, 2, QTableWidgetItem(str(pr.get("unit", ""))))
            self.tbl.setItem(r, 3, QTableWidgetItem(str(pr.get("description", ""))))
        lay.addWidget(self.tbl, stretch=1)

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _accept(self) -> None:
        rows = sorted({idx.row() for idx in self.tbl.selectedIndexes()})
        self.selected_params = [
            copy.deepcopy(self.tbl.item(r, 0).data(Qt.ItemDataRole.UserRole))
            for r in rows
            if self.tbl.item(r, 0) is not None
        ]
        self.accept()


# ---------------------------------------------------------------------------
# Undo Command (full JSON snapshot — byte-for-byte deterministic)
# ---------------------------------------------------------------------------

class ReplaceSymbolDocCommand(QUndoCommand):
    def __init__(
        self,
        owner: SymbolEditorWindow,
        before: dict[str, Any],
        after: dict[str, Any],
        text: str = "Edit Symbol",
    ) -> None:
        super().__init__(text)
        self._owner = owner
        self._before = copy.deepcopy(before)
        self._after = copy.deepcopy(after)

    def redo(self) -> None:
        self._owner._apply_sym_snapshot(copy.deepcopy(self._after))

    def undo(self) -> None:
        self._owner._apply_sym_snapshot(copy.deepcopy(self._before))


# ---------------------------------------------------------------------------
# Interactive Vector Canvas
# ---------------------------------------------------------------------------

class SymbolCanvasScene(QGraphicsScene):
    selection_changed_custom = pyqtSignal()
    cursor_moved = pyqtSignal(int, int)

    def __init__(self, editor: SymbolEditorWindow) -> None:
        super().__init__(-800, -800, 1600, 1600)
        self.editor = editor
        self.mode = "select"
        self.grid_size = GRID
        self.snap_enabled = True
        self.show_grid = True
        self.show_bbox = True
        self.show_origin = True
        self.show_pin_names = True
        self.show_pin_numbers = False
        self.preview_rotation = 0
        self.preview_mirror = False

        self.selected_prim_indices: set[int] = set()
        self.selected_pin_indices: set[int] = set()
        self._drag_start: Optional[tuple[float, float]] = None
        self._preview_prim: Optional[dict[str, Any]] = None
        self._poly_pts: list[dict[str, float]] = []

        self._dragging_selection = False
        self._drag_last: Optional[tuple[float, float]] = None
        self._drag_before: Optional[dict[str, Any]] = None
        self._dragging_handle: Optional[tuple[int, str]] = None

    @property
    def selected_prim_idx(self) -> Optional[int]:
        return next(iter(sorted(self.selected_prim_indices)), None)

    @selected_prim_idx.setter
    def selected_prim_idx(self, val: Optional[int]) -> None:
        self.selected_prim_indices = set() if val is None else {val}

    @property
    def selected_pin_idx(self) -> Optional[int]:
        return next(iter(sorted(self.selected_pin_indices)), None)

    @selected_pin_idx.setter
    def selected_pin_idx(self, val: Optional[int]) -> None:
        self.selected_pin_indices = set() if val is None else {val}

    def _snap_pos(self, x: float, y: float, force_free: bool = False) -> tuple[float, float]:
        if not self.snap_enabled or force_free:
            return (round(x, 1), round(y, 1))
        return (float(_snap(x, self.grid_size)), float(_snap(y, self.grid_size)))

    def set_mode(self, mode: str) -> None:
        if mode not in ("polygon", "polyline"):
            self._poly_pts.clear()
        self._preview_prim = None
        self._drag_start = None
        self._dragging_handle = None
        self._dragging_selection = False
        self.mode = mode
        self.update()

    def _emit_sel(self) -> None:
        self.update()
        self.selection_changed_custom.emit()

    def _pt_preview(self, x: float, y: float) -> QPointF:
        lx = -x if self.preview_mirror else x
        ly = y
        rot = self.preview_rotation % 360
        if rot == 90:
            return QPointF(-ly, lx)
        if rot == 180:
            return QPointF(-lx, -ly)
        if rot == 270:
            return QPointF(ly, -lx)
        return QPointF(lx, ly)

    def _is_preview_transformed(self) -> bool:
        return (self.preview_rotation % 360) != 0 or self.preview_mirror

    def drawBackground(self, p: QPainter, rect: QRectF) -> None:  # noqa: N802
        p.fillRect(rect, _BG_CANVAS)
        g = max(1, self.grid_size)
        if self.show_grid:
            step = g if g >= 5 else 5
            major = step * 5
            left = int(math.floor(rect.left() / step)) * step
            right = int(math.ceil(rect.right() / step)) * step
            top = int(math.floor(rect.top() / step)) * step
            bottom = int(math.ceil(rect.bottom() / step)) * step
            # Cap grid density when heavily zoomed out.
            if (right - left) / step <= 260:
                p.setPen(QPen(_GRID_MINOR, 0.7))
                for x in range(left, right + 1, step):
                    if x % major != 0:
                        p.drawLine(x, top, x, bottom)
                for y in range(top, bottom + 1, step):
                    if y % major != 0:
                        p.drawLine(left, y, right, y)
            p.setPen(QPen(_GRID_MAJOR, 1.0))
            for x in range(left - (left % major), right + 1, major):
                p.drawLine(x, top, x, bottom)
            for y in range(top - (top % major), bottom + 1, major):
                p.drawLine(left, y, right, y)

        if self.show_origin:
            p.setPen(QPen(QColor(76, 201, 240, 110), 1.0, Qt.PenStyle.DashLine))
            p.drawLine(-18, 0, 18, 0)
            p.drawLine(0, -18, 0, 18)
            p.drawEllipse(QPointF(0, 0), 3, 3)

    def _draw_pin(self, p: QPainter, idx: int, pin: dict[str, Any], pt_fn: Callable[[float, float], QPointF]) -> None:
        px, py = float(pin.get("x", 0)), float(pin.get("y", 0))
        pos = pt_fn(px, py)
        dom = str(pin.get("domain", "analog"))
        is_sel = idx in self.selected_pin_indices
        col = _SEL_COLOR if is_sel else _PIN_COLORS.get(dom, _PIN_COLORS["analog"])
        orient = str(pin.get("orientation", "left"))
        direction = str(pin.get("direction", "passive"))

        # Subtle direction triangle near hotspot.
        p.setPen(QPen(col, 1.2))
        p.setBrush(QBrush(col if is_sel else Qt.BrushStyle.NoBrush))
        if direction in ("input", "output", "inout"):
            dx, dy = {"left": (1, 0), "right": (-1, 0), "top": (0, 1), "bottom": (0, -1)}.get(orient, (1, 0))
            if direction == "output":
                dx, dy = -dx, -dy
            tip = pt_fn(px + dx * 6.5, py + dy * 6.5)
            p.drawLine(pos, tip)

        p.setPen(QPen(_BG_CANVAS, 1.0))
        p.setBrush(QBrush(col))
        r = 4.5 if is_sel else 3.4
        p.drawEllipse(pos, r, r)

        # Smart non-clipping label sizing with QFontMetricsF.
        if self.show_pin_names and pin.get("show_name", True):
            label = str(pin.get("name", pin.get("id", "")))
            font = QFont("Consolas", 7)
            p.setFont(font)
            fm = QFontMetricsF(font)
            tw = fm.horizontalAdvance(label) + 4.0
            th = fm.lineSpacing() + 1.0
            # Place name slightly past the hotspot AWAY from the pin stub/body edge to avoid overlap.
            gap = 7.0
            if orient == "left":
                tr = QRectF(pos.x() - tw - gap, pos.y() - th * 0.5, tw, th)
                align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            elif orient == "right":
                tr = QRectF(pos.x() + gap, pos.y() - th * 0.5, tw, th)
                align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            elif orient == "top":
                tr = QRectF(pos.x() - tw * 0.5, pos.y() - th - gap, tw, th)
                align = Qt.AlignmentFlag.AlignCenter
            else:
                tr = QRectF(pos.x() - tw * 0.5, pos.y() + gap, tw, th)
                align = Qt.AlignmentFlag.AlignCenter
            p.setPen(col)
            p.drawText(tr, align, label)

        if self.show_pin_numbers or pin.get("show_pin_number", False):
            sym = self.editor.sym
            binding = sym.get("binding", {}) if isinstance(sym, dict) else {}
            pin_order = binding.get("pin_order") if isinstance(binding, dict) else None
            pid = str(pin.get("id", ""))
            if isinstance(pin_order, list) and pid in pin_order:
                pnum = str(pin_order.index(pid) + 1)
            else:
                pnum = str(idx + 1)
            font = QFont("Consolas", 6)
            p.setFont(font)
            fm = QFontMetricsF(font)
            nw = fm.horizontalAdvance(pnum) + 3.0
            nh = fm.lineSpacing()
            p.setPen(QColor("#8ea0b8"))
            if orient == "left":
                nr = QRectF(pos.x() + 3.0, pos.y() - nh - 1.0, nw, nh)
            elif orient == "right":
                nr = QRectF(pos.x() - nw - 3.0, pos.y() - nh - 1.0, nw, nh)
            elif orient == "top":
                nr = QRectF(pos.x() + 4.0, pos.y() + 1.0, nw, nh)
            else:
                nr = QRectF(pos.x() + 4.0, pos.y() - nh - 1.0, nw, nh)
            p.drawText(nr, Qt.AlignmentFlag.AlignCenter, pnum)

    def drawForeground(self, p: QPainter, _rect: QRectF) -> None:  # noqa: N802
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        sym = self.editor.sym
        pt_fn = self._pt_preview if self._is_preview_transformed() else (lambda x, y: QPointF(x, y))

        if self.show_bbox and sym.get("primitives"):
            x0, y0, x1, y1 = symbol_primitives_bounds(sym.get("primitives", []), sym.get("pins", []))
            a, b = pt_fn(x0, y0), pt_fn(x1, y1)
            br = QRectF(min(a.x(), b.x()), min(a.y(), b.y()), abs(b.x() - a.x()), abs(b.y() - a.y()))
            p.setPen(QPen(_BBOX_COLOR, 0.8, Qt.PenStyle.DotLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(br)

        tokens = {
            "REF": f"{sym.get('ref_prefix', 'U')}1",
            "VALUE": next((str(pr.get("default", "")) for pr in sym.get("params", []) if str(pr.get("name", "")).lower() == "value"), "1k"),
            "MODEL": str(sym.get("binding", {}).get("model_name") or sym.get("binding", {}).get("subckt_name") or "MOD"),
        }

        draw_symbol_primitives(
            p, sym.get("primitives", []), pt_fn,
            tokens=tokens,
            highlight_indices=self.selected_prim_indices if not self._is_preview_transformed() else None,
        )

        if self._preview_prim is not None:
            draw_symbol_primitives(p, [self._preview_prim], lambda x, y: QPointF(x, y), base_color=QColor("#4cc9f0"))
        if self._poly_pts:
            poly_preview = {
                "type": "polygon" if self.mode == "polygon" and len(self._poly_pts) >= 3 else "polyline",
                "points": self._poly_pts,
                "stroke_width": 1.6,
                "stroke_style": "dash",
                "color_role": "accent",
                "fill": "none",
            }
            draw_symbol_primitives(p, [poly_preview], lambda x, y: QPointF(x, y), base_color=QColor("#4cc9f0"))
            for pt in self._poly_pts:
                p.setPen(QPen(_HANDLE_BORDER, 0.8))
                p.setBrush(QBrush(_HANDLE_FILL))
                p.drawEllipse(QPointF(pt["x"], pt["y"]), 2.8, 2.8)

        for idx, pin in enumerate(sym.get("pins", [])):
            self._draw_pin(p, idx, pin, pt_fn)

        # Draw resize / vertex handles when a single primitive is selected (in normal edit orientation).
        if not self._is_preview_transformed() and len(self.selected_prim_indices) == 1 and not self.selected_pin_indices:
            pidx = next(iter(self.selected_prim_indices))
            prims = sym.get("primitives", [])
            if 0 <= pidx < len(prims):
                for _hid, hx, hy in _prim_handles(prims[pidx]):
                    p.setPen(QPen(_HANDLE_BORDER, 1.0))
                    p.setBrush(QBrush(_HANDLE_FILL))
                    p.drawRect(QRectF(hx - 3.2, hy - 3.2, 6.4, 6.4))

    def _hit_handle(self, x: float, y: float) -> Optional[tuple[int, str]]:
        if self._is_preview_transformed() or len(self.selected_prim_indices) != 1 or self.selected_pin_indices:
            return None
        pidx = next(iter(self.selected_prim_indices))
        prims = self.editor.sym.get("primitives", [])
        if not (0 <= pidx < len(prims)):
            return None
        for hid, hx, hy in _prim_handles(prims[pidx]):
            if math.hypot(x - hx, y - hy) <= 6.5:
                return (pidx, hid)
        return None

    def _hit_pin(self, x: float, y: float) -> Optional[int]:
        for idx, pin in enumerate(self.editor.sym.get("pins", [])):
            if math.hypot(x - float(pin.get("x", 0)), y - float(pin.get("y", 0))) <= 7.5:
                return idx
        return None

    def _hit_prim(self, x: float, y: float) -> Optional[int]:
        prims = self.editor.sym.get("primitives", [])
        for idx in range(len(prims) - 1, -1, -1):
            if _hit_test_prim(prims[idx], x, y, tol=5.5):
                return idx
        return None

    def _make_prim_from_drag(self, x1: float, y1: float, x2: float, y2: float) -> Optional[dict[str, Any]]:
        if self.mode == "line":
            if math.hypot(x2 - x1, y2 - y1) < 1.0:
                return None
            return _line_prim(x1, y1, x2, y2, role="body", width=1.8)
        if self.mode == "rect":
            if abs(x2 - x1) < 1.0 or abs(y2 - y1) < 1.0:
                return None
            return {
                "type": "rect",
                "x": min(x1, x2), "y": min(y1, y2),
                "w": abs(x2 - x1), "h": abs(y2 - y1),
                "stroke_width": 2.0, "stroke_style": "solid", "color_role": "body", "fill": "body",
            }
        if self.mode == "circle":
            r = math.hypot(x2 - x1, y2 - y1)
            if self.snap_enabled:
                r = _snap(r, max(5, self.grid_size))
            if r < 2.0:
                return None
            return {
                "type": "circle",
                "x": x1, "y": y1, "r": r,
                "stroke_width": 2.0, "stroke_style": "solid", "color_role": "body", "fill": "none",
            }
        if self.mode == "ellipse":
            rx, ry = abs(x2 - x1), abs(y2 - y1)
            if rx < 2.0 or ry < 2.0:
                return None
            return {
                "type": "ellipse",
                "x": (x1 + x2) * 0.5, "y": (y1 + y2) * 0.5,
                "rx": rx * 0.5, "ry": ry * 0.5,
                "stroke_width": 2.0, "stroke_style": "solid", "color_role": "body", "fill": "none",
            }
        if self.mode == "arc":
            r = math.hypot(x2 - x1, y2 - y1)
            if r < 4.0:
                return None
            start_deg = math.degrees(math.atan2(-(y2 - y1), x2 - x1)) % 360.0
            return {
                "type": "arc",
                "x": x1, "y": y1, "r": round(r, 1),
                "start_deg": round(start_deg, 1), "span_deg": 180.0,
                "stroke_width": 2.0, "stroke_style": "solid", "color_role": "body", "fill": "none",
            }
        return None

    def finish_polygon(self) -> None:
        if len(self._poly_pts) >= 2:
            ptype = "polygon" if (self.mode == "polygon" and len(self._poly_pts) >= 3) else "polyline"
            prim = {
                "type": ptype,
                "points": copy.deepcopy(self._poly_pts),
                "stroke_width": 2.0, "stroke_style": "solid", "color_role": "body", "fill": "none",
            }
            self.editor.add_primitive(prim)
            self.selected_prim_indices = {len(self.editor.sym.get("primitives", [])) - 1}
            self.selected_pin_indices.clear()
            self._emit_sel()
        self._poly_pts.clear()
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        pos = event.scenePos()
        force_free = bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
        sx, sy = self._snap_pos(pos.x(), pos.y(), force_free=force_free)

        if event.button() == Qt.MouseButton.RightButton:
            if self.mode in ("polygon", "polyline") and self._poly_pts:
                self.finish_polygon()
            elif self.mode != "select":
                self.editor._set_tool("select")
            else:
                self.editor._show_canvas_context_menu(event.screenPos(), pos)
            return

        if event.button() != Qt.MouseButton.LeftButton:
            return

        if self._is_preview_transformed() and self.mode == "select":
            return

        if self.mode == "select":
            shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)

            # 1. Resize / vertex handle takes priority.
            hit_h = self._hit_handle(pos.x(), pos.y())
            if hit_h is not None:
                self._dragging_handle = hit_h
                self._drag_before = copy.deepcopy(self.editor.sym)
                return

            # 2. Pin hotspot.
            pin_idx = self._hit_pin(pos.x(), pos.y())
            if pin_idx is not None:
                if shift:
                    if pin_idx in self.selected_pin_indices:
                        self.selected_pin_indices.discard(pin_idx)
                    else:
                        self.selected_pin_indices.add(pin_idx)
                elif pin_idx not in self.selected_pin_indices:
                    self.selected_pin_indices = {pin_idx}
                    self.selected_prim_indices.clear()
                self._dragging_selection = True
                self._drag_last = (sx, sy)
                self._drag_before = copy.deepcopy(self.editor.sym)
                self._emit_sel()
                return

            # 3. Primitive body.
            prim_idx = self._hit_prim(pos.x(), pos.y())
            if prim_idx is not None:
                if shift:
                    if prim_idx in self.selected_prim_indices:
                        self.selected_prim_indices.discard(prim_idx)
                    else:
                        self.selected_prim_indices.add(prim_idx)
                elif prim_idx not in self.selected_prim_indices:
                    self.selected_prim_indices = {prim_idx}
                    self.selected_pin_indices.clear()
                self._dragging_selection = True
                self._drag_last = (sx, sy)
                self._drag_before = copy.deepcopy(self.editor.sym)
                self._emit_sel()
                return

            if not shift:
                self.selected_prim_indices.clear()
                self.selected_pin_indices.clear()
                self._emit_sel()

        elif self.mode in ("line", "rect", "circle", "ellipse", "arc"):
            self._drag_start = (sx, sy)
            self._preview_prim = None
        elif self.mode in ("polygon", "polyline"):
            self._poly_pts.append({"x": sx, "y": sy})
            self.update()
        elif self.mode == "text":
            txt, ok = QInputDialog.getText(
                self.editor, "Add Text", "Text (supports {REF}, {VALUE}, {MODEL}):", text="{REF}"
            )
            if ok and txt.strip():
                self.editor.add_primitive({
                    "type": "text", "x": sx, "y": sy, "text": txt.strip(),
                    "stroke_width": 1.0, "stroke_style": "solid", "color_role": "accent", "fill": "none", "font_size": 9,
                })
                self.selected_prim_indices = {len(self.editor.sym.get("primitives", [])) - 1}
                self.selected_pin_indices.clear()
                self._emit_sel()
        elif self.mode == "pin":
            n = len(self.editor.sym.get("pins", [])) + 1
            orient = "left" if sx <= 0 else "right"
            if abs(sy) > abs(sx) and sy < 0:
                orient = "top"
            elif abs(sy) > abs(sx) and sy > 0:
                orient = "bottom"
            dom = "digital" if self.editor.sym.get("domain") == "digital" else "analog"
            self.editor.add_pin(_pin_dict(f"P{n}", f"P{n}", int(sx), int(sy), orient, "passive", dom))
            self.selected_pin_indices = {len(self.editor.sym.get("pins", [])) - 1}
            self.selected_prim_indices.clear()
            self._emit_sel()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.scenePos()
        force_free = bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
        sx, sy = self._snap_pos(pos.x(), pos.y(), force_free=force_free)
        self.cursor_moved.emit(int(round(sx)), int(round(sy)))

        if self._dragging_handle is not None:
            pidx, hid = self._dragging_handle
            prims = self.editor.sym.get("primitives", [])
            if 0 <= pidx < len(prims):
                _apply_prim_handle_drag(prims[pidx], hid, sx, sy)
                self.update()
            return

        if self._dragging_selection and self._drag_last is not None:
            dx, dy = sx - self._drag_last[0], sy - self._drag_last[1]
            if dx != 0 or dy != 0:
                prims = self.editor.sym.get("primitives", [])
                pins = self.editor.sym.get("pins", [])
                for pidx in self.selected_prim_indices:
                    if 0 <= pidx < len(prims):
                        _translate_prim(prims[pidx], dx, dy)
                for idx in self.selected_pin_indices:
                    if 0 <= idx < len(pins):
                        pins[idx]["x"] = int(round(pins[idx]["x"] + dx))
                        pins[idx]["y"] = int(round(pins[idx]["y"] + dy))
                self._drag_last = (sx, sy)
                self.update()
            return

        if self._drag_start is not None and self.mode in ("line", "rect", "circle", "ellipse", "arc"):
            self._preview_prim = self._make_prim_from_drag(self._drag_start[0], self._drag_start[1], sx, sy)
            self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._dragging_handle is not None or self._dragging_selection:
            self._dragging_handle = None
            self._dragging_selection = False
            self._drag_last = None
            before = self._drag_before
            self._drag_before = None
            if before is not None and before != self.editor.sym:
                recompute_symbol_bbox(self.editor.sym)
                after = copy.deepcopy(self.editor.sym)
                self.editor.sym = before
                self.editor.undo_stack.push(ReplaceSymbolDocCommand(self.editor, before, after, "Move / Resize"))
            return

        if self._drag_start is not None and self.mode in ("line", "rect", "circle", "ellipse", "arc"):
            pos = event.scenePos()
            force_free = bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
            sx, sy = self._snap_pos(pos.x(), pos.y(), force_free=force_free)
            prim = self._make_prim_from_drag(self._drag_start[0], self._drag_start[1], sx, sy)
            self._drag_start = None
            self._preview_prim = None
            if prim is not None:
                self.editor.add_primitive(prim)
                self.selected_prim_indices = {len(self.editor.sym.get("primitives", [])) - 1}
                self.selected_pin_indices.clear()
                self._emit_sel()
            self.update()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        pos = event.scenePos()
        if self.mode in ("polygon", "polyline") and self._poly_pts:
            self.finish_polygon()
            return
        if self.mode == "select" and not self._is_preview_transformed():
            prim_idx = self._hit_prim(pos.x(), pos.y())
            if prim_idx is not None:
                prim = self.editor.sym["primitives"][prim_idx]
                if prim.get("type") == "text":
                    self.selected_prim_indices = {prim_idx}
                    self.selected_pin_indices.clear()
                    self.editor._edit_selected_text()
                    return
                if prim.get("type") in ("polygon", "polyline"):
                    self.editor._insert_vertex_near(prim_idx, pos.x(), pos.y())
                    return
        super().mouseDoubleClickEvent(event)


class SymbolCanvasView(QGraphicsView):
    def __init__(self, scene: SymbolCanvasScene) -> None:
        super().__init__(scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setMouseTracking(True)
        self._panning = False
        self._pan_start = QPointF()
        self.scale(2.8, 2.8)
        self.centerOn(0, 0)

    def wheelEvent(self, event) -> None:  # noqa: N802
        factor = 1.15 if event.angleDelta().y() > 0 else (1.0 / 1.15)
        cur = self.transform().m11()
        if 0.35 <= cur * factor <= 14.0:
            self.scale(factor, factor)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.MiddleButton:
            self._panning = True
            self._pan_start = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._panning:
            delta = event.position() - self._pan_start
            self._pan_start = event.position()
            self.horizontalScrollBar().setValue(int(self.horizontalScrollBar().value() - delta.x()))
            self.verticalScrollBar().setValue(int(self.verticalScrollBar().value() - delta.y()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.MiddleButton and self._panning:
            self._panning = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def fit_symbol(self, sym: dict[str, Any]) -> None:
        x0, y0, x1, y1 = symbol_primitives_bounds(sym.get("primitives", []), sym.get("pins", []))
        rect = QRectF(x0 - 24, y0 - 24, max(48.0, x1 - x0 + 48), max(48.0, y1 - y0 + 48))
        self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)


# ---------------------------------------------------------------------------
# Main Symbol Designer Window
# ---------------------------------------------------------------------------

class SymbolEditorWindow(QMainWindow):
    symbol_saved = pyqtSignal(Path, str)

    def __init__(
        self,
        workspace: Optional[Workspace] = None,
        symbol_path: Optional[Path] = None,
        symbol_dict: Optional[dict[str, Any]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.workspace = workspace
        self.symbol_path: Optional[Path] = symbol_path.resolve() if symbol_path else None
        self.undo_stack = QUndoStack(self)
        self._loading_ui = False
        self._clipboard: list[dict[str, Any]] = []

        if symbol_dict is not None:
            self.sym: dict[str, Any] = copy.deepcopy(symbol_dict)
        elif self.symbol_path is not None and self.symbol_path.is_file():
            self.sym = json.loads(self.symbol_path.read_text(encoding="utf-8"))
        else:
            self.sym = make_symbol_template("blank_ic")

        if _APP_ICON.exists():
            self.setWindowIcon(QIcon(str(_APP_ICON)))
        set_window_app_id(self, "mixsim.symbol_editor", _APP_ICON if _APP_ICON.exists() else None, "MixSim Symbol Designer")
        self.resize(1320, 820)
        self.setStyleSheet(DARK_STYLESHEET)

        self._build_toolbar()
        self._build_ui()
        self._install_shortcuts()
        self.undo_stack.cleanChanged.connect(self._on_clean_changed)
        self._refresh_all_fields()
        self._update_title()

    def _on_clean_changed(self, _clean: bool) -> None:
        self._update_title()

    def closeEvent(self, event) -> None:  # noqa: N802
        try:
            if not sip.isdeleted(self.undo_stack):
                self.undo_stack.cleanChanged.disconnect(self._on_clean_changed)
        except Exception:
            pass
        super().closeEvent(event)

    def _update_title(self) -> None:
        if sip.isdeleted(self) or not hasattr(self, "undo_stack") or sip.isdeleted(self.undo_stack):
            return
        mark = "*" if not self.undo_stack.isClean() else ""
        ws_tag = f"[{self.workspace.name}] - " if self.workspace else ""
        self.setWindowTitle(f"MixSim Symbol Designer - {ws_tag}{self.sym.get('id', 'symbol')}{mark}")

    def _install_shortcuts(self) -> None:
        def bind(key: str, fn: Callable[[], Any]) -> None:
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)

        bind("Ctrl+D", self.duplicate_selected)
        bind("Ctrl+C", self.copy_selected)
        bind("Ctrl+V", self.paste_clipboard)
        bind("R", lambda: self.transform_selected("rot90"))
        bind("H", lambda: self.transform_selected("flip_h"))
        bind("V", lambda: self.transform_selected("flip_v"))
        bind("F", lambda: self.view.fit_symbol(self.sym))
        bind("G", self._toggle_snap)
        bind("Escape", lambda: self._set_tool("select"))
        bind("Left", lambda: self.nudge_selected(-self.scene.grid_size, 0))
        bind("Right", lambda: self.nudge_selected(self.scene.grid_size, 0))
        bind("Up", lambda: self.nudge_selected(0, -self.scene.grid_size))
        bind("Down", lambda: self.nudge_selected(0, self.scene.grid_size))
        bind("Shift+Left", lambda: self.nudge_selected(-1, 0))
        bind("Shift+Right", lambda: self.nudge_selected(1, 0))
        bind("Shift+Up", lambda: self.nudge_selected(0, -1))
        bind("Shift+Down", lambda: self.nudge_selected(0, 1))

    def _build_toolbar(self) -> None:
        tb = QToolBar("Actions")
        tb.setMovable(False)

        base_btn = QPushButton("From Generic Base...")
        base_btn.setToolTip("Choose any built-in generic component to derive your symbol and simulation parameters from")
        base_btn.clicked.connect(self.choose_base_component)
        tb.addWidget(base_btn)

        tmpl_btn = QToolButton()
        tmpl_btn.setText("Templates")
        tmpl_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        tmpl_menu = QMenu(tmpl_btn)
        for label, key in (
            ("Blank IC Package", "blank_ic"),
            ("Op-Amp Triangle", "opamp"),
            ("Logic Block (Verilator)", "logic_block"),
            ("Passive 2-Pin", "passive_2pin"),
        ):
            tmpl_menu.addAction(label, lambda k=key: self.apply_template(k))
        tmpl_btn.setMenu(tmpl_menu)
        tb.addWidget(tmpl_btn)
        tb.addSeparator()

        undo_act = self.undo_stack.createUndoAction(self, "Undo")
        undo_act.setShortcut("Ctrl+Z")
        redo_act = self.undo_stack.createRedoAction(self, "Redo")
        redo_act.setShortcut("Ctrl+Y")
        tb.addActions([undo_act, redo_act])
        tb.addSeparator()

        for label, tip, fn in (
            ("Duplicate", "Duplicate selected (Ctrl+D)", self.duplicate_selected),
            ("Rot 90", "Rotate selected 90 deg (R)", lambda: self.transform_selected("rot90")),
            ("Flip H", "Flip selected horizontally (H)", lambda: self.transform_selected("flip_h")),
            ("Flip V", "Flip selected vertically (V)", lambda: self.transform_selected("flip_v")),
            ("Front", "Bring to front", lambda: self.reorder_selected("front")),
            ("Back", "Send to back", lambda: self.reorder_selected("back")),
            ("Delete", "Delete selected (Delete)", self.delete_selected),
        ):
            act = QAction(label, self)
            act.setToolTip(tip)
            if label == "Delete":
                act.setShortcut("Delete")
            act.triggered.connect(fn)
            tb.addAction(act)
        tb.addSeparator()

        tb.addWidget(QLabel(" Grid: "))
        self.grid_combo = QComboBox()
        for g in (1, 5, 10, 20):
            self.grid_combo.addItem(f"{g}", g)
        self.grid_combo.setCurrentIndex(2)
        self.grid_combo.currentIndexChanged.connect(self._on_grid_changed)
        tb.addWidget(self.grid_combo)

        self.snap_act = QAction("Snap", self)
        self.snap_act.setCheckable(True)
        self.snap_act.setChecked(True)
        self.snap_act.toggled.connect(self._set_snap)
        tb.addAction(self.snap_act)

        fit_act = QAction("Fit", self)
        fit_act.setToolTip("Fit symbol in view (F)")
        fit_act.triggered.connect(lambda: self.view.fit_symbol(self.sym))
        tb.addAction(fit_act)

        tb.addSeparator()
        val_act = QAction("Validate", self)
        val_act.triggered.connect(self.validate_symbol)
        save_act = QAction("Save", self)
        save_act.setShortcut("Ctrl+S")
        save_act.triggered.connect(self.save_symbol)
        tb.addActions([val_act, save_act])
        self.addToolBar(tb)

    def _build_ui(self) -> None:
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left vertical drawing tool strip
        tool_strip = QFrame()
        tool_strip.setFixedWidth(92)
        tool_strip.setStyleSheet("QFrame { background: #131a23; border-right: 1px solid #243142; }")
        tl = QVBoxLayout(tool_strip)
        tl.setContentsMargins(6, 8, 6, 8)
        tl.setSpacing(4)
        hdr = QLabel("TOOLS")
        hdr.setStyleSheet("color: #7c90ad; font-size: 9px; font-weight: bold; letter-spacing: 0.8px;")
        hdr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tl.addWidget(hdr)

        self._tool_actions: dict[str, QAction] = {}
        self._tool_group = QButtonGroup(self)
        self._tool_group.setExclusive(True)
        self._tool_buttons: dict[str, QToolButton] = {}
        for label, mode, tip in (
            ("Select", "select", "Select, drag, and resize elements (Esc)"),
            ("Pin", "pin", "Place electrical pin hotspot"),
            ("Line", "line", "Draw straight line"),
            ("Polyline", "polyline", "Draw open polyline (double-click/right-click to finish)"),
            ("Rect", "rect", "Draw rectangle"),
            ("Circle", "circle", "Draw circle from center"),
            ("Ellipse", "ellipse", "Draw ellipse across bounding box"),
            ("Arc", "arc", "Draw circular arc"),
            ("Polygon", "polygon", "Draw closed polygon (double-click/right-click to finish)"),
            ("Text", "text", "Place text ({REF}, {VALUE}, {MODEL}, or label)"),
        ):
            act = QAction(label, self)
            act.setCheckable(True)
            act.setChecked(mode == "select")
            act.triggered.connect(lambda _c, m=mode: self._set_tool(m))
            self._tool_actions[mode] = act

            btn = QToolButton()
            btn.setText(label)
            btn.setToolTip(tip)
            btn.setCheckable(True)
            btn.setChecked(mode == "select")
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setMinimumHeight(28)
            btn.setStyleSheet(
                "QToolButton { background: #18212c; border: 1px solid #263244; border-radius: 4px; color: #d9e1ec; font-size: 10px; }"
                "QToolButton:hover { border-color: #4cc9f0; background: #1f2b3b; }"
                "QToolButton:checked { background: #1b3b55; border: 1.5px solid #4cc9f0; color: #ffffff; font-weight: bold; }"
            )
            btn.clicked.connect(lambda _c, m=mode: self._set_tool(m))
            self._tool_group.addButton(btn)
            self._tool_buttons[mode] = btn
            tl.addWidget(btn)

        tl.addSpacing(8)
        vhdr = QLabel("VIEW")
        vhdr.setStyleSheet("color: #7c90ad; font-size: 9px; font-weight: bold; letter-spacing: 0.8px;")
        vhdr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tl.addWidget(vhdr)
        self.chk_show_names = QCheckBox("Names")
        self.chk_show_names.setChecked(True)
        self.chk_show_names.toggled.connect(lambda v: (setattr(self.scene, "show_pin_names", v), self.scene.update()))
        self.chk_show_nums = QCheckBox("Numbers")
        self.chk_show_nums.setChecked(False)
        self.chk_show_nums.toggled.connect(lambda v: (setattr(self.scene, "show_pin_numbers", v), self.scene.update()))
        self.chk_show_bbox = QCheckBox("BBox")
        self.chk_show_bbox.setChecked(True)
        self.chk_show_bbox.toggled.connect(lambda v: (setattr(self.scene, "show_bbox", v), self.scene.update()))
        for c in (self.chk_show_names, self.chk_show_nums, self.chk_show_bbox):
            c.setStyleSheet("font-size: 10px; color: #9fb0c7;")
            tl.addWidget(c)

        tl.addSpacing(6)
        phdr = QLabel("PREVIEW")
        phdr.setStyleSheet("color: #7c90ad; font-size: 9px; font-weight: bold; letter-spacing: 0.8px;")
        phdr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tl.addWidget(phdr)
        self.preview_rot_combo = QComboBox()
        self.preview_rot_combo.addItems(["0", "90", "180", "270"])
        self.preview_rot_combo.setToolTip("Preview schematic rotation")
        self.preview_rot_combo.currentTextChanged.connect(
            lambda t: (setattr(self.scene, "preview_rotation", int(t)), self.scene.update())
        )
        tl.addWidget(self.preview_rot_combo)
        self.preview_mir_chk = QCheckBox("Mirror")
        self.preview_mir_chk.setStyleSheet("font-size: 10px; color: #9fb0c7;")
        self.preview_mir_chk.toggled.connect(
            lambda v: (setattr(self.scene, "preview_mirror", v), self.scene.update())
        )
        tl.addWidget(self.preview_mir_chk)
        tl.addStretch(1)

        # Center: canvas + mapping banner + diagnostics
        center = QWidget()
        cv = QVBoxLayout(center)
        cv.setContentsMargins(6, 6, 6, 6)
        cv.setSpacing(4)
        self.scene = SymbolCanvasScene(self)
        self.view = SymbolCanvasView(self.scene)
        self.scene.selection_changed_custom.connect(self._refresh_selection_inspector)
        self.scene.cursor_moved.connect(self._on_cursor_moved)
        cv.addWidget(self.view, stretch=1)

        self.mapping_lbl = QLabel("")
        self.mapping_lbl.setStyleSheet("padding: 4px 8px; border-radius: 4px;")
        cv.addWidget(self.mapping_lbl)

        self.diag_list = QListWidget()
        self.diag_list.setMaximumHeight(96)
        self.diag_list.setFont(QFont("Consolas", 9))
        cv.addWidget(self.diag_list)

        left_wrap = QWidget()
        lwl = QHBoxLayout(left_wrap)
        lwl.setContentsMargins(0, 0, 0, 0)
        lwl.setSpacing(0)
        lwl.addWidget(tool_strip)
        lwl.addWidget(center, stretch=1)
        splitter.addWidget(left_wrap)

        # Right: tabbed studio inspector
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_properties_tab(), "Properties")
        self.tabs.addTab(self._build_pins_tab(), "Pins")
        self.tabs.addTab(self._build_simulation_tab(), "Simulation")
        self.tabs.addTab(self._build_params_tab(), "Parameters")
        splitter.addWidget(self.tabs)
        splitter.setSizes([770, 520])

        self.setCentralWidget(splitter)
        self.setStatusBar(QStatusBar())
        self.coord_lbl = QLabel("X: 0  Y: 0")
        self.coord_lbl.setStyleSheet("color: #9fb0c7; padding: 0 8px;")
        self.statusBar().addPermanentWidget(self.coord_lbl)
        self.statusBar().showMessage("Drag any shape, handle, text, or pin. Middle-drag to pan, Wheel to zoom, Alt=free move.")

    def _build_properties_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(8)

        # Base generic component summary card
        base_box = QGroupBox("Base Generic Component")
        bl = QHBoxLayout(base_box)
        self.base_lbl = QLabel("Custom (none)")
        self.base_lbl.setStyleSheet("color: #4cc9f0; font-weight: bold;")
        pick_base_btn = QPushButton("Change...")
        pick_base_btn.clicked.connect(self.choose_base_component)
        bl.addWidget(self.base_lbl, stretch=1)
        bl.addWidget(pick_base_btn)
        lay.addWidget(base_box)

        # Symbol Identity
        self.id_box = QGroupBox("Symbol Identity")
        form = QFormLayout(self.id_box)
        self.id_edit = QLineEdit()
        self.name_edit = QLineEdit()
        self.cat_edit = QLineEdit()
        self.prefix_edit = QLineEdit()
        self.desc_edit = QLineEdit()
        self.tags_edit = QLineEdit()
        self.tags_edit.setPlaceholderText("comma-separated search tags")
        self.domain_combo = QComboBox()
        self.domain_combo.addItems(["analog", "digital", "mixed"])
        self.backend_combo = QComboBox()
        self.backend_combo.addItems(["ngspice_primitive", "ngspice_model", "ngspice_subckt", "verilator_dcosim"])
        self.rot_chk = QCheckBox("Allow Rotate")
        self.mir_chk = QCheckBox("Allow Mirror")

        form.addRow("Symbol ID", self.id_edit)
        form.addRow("Display Name", self.name_edit)
        form.addRow("Category", self.cat_edit)
        form.addRow("Ref Prefix", self.prefix_edit)
        form.addRow("Description", self.desc_edit)
        form.addRow("Tags", self.tags_edit)
        form.addRow("Domain", self.domain_combo)
        form.addRow("Backend", self.backend_combo)
        rm_row = QHBoxLayout()
        rm_row.addWidget(self.rot_chk)
        rm_row.addWidget(self.mir_chk)
        form.addRow("Transforms", rm_row)
        lay.addWidget(self.id_box)

        for ed in (self.id_edit, self.name_edit, self.cat_edit, self.prefix_edit, self.desc_edit, self.tags_edit):
            ed.editingFinished.connect(self._commit_identity_from_ui)
        self.domain_combo.currentTextChanged.connect(lambda _t: self._commit_identity_from_ui())
        self.backend_combo.currentTextChanged.connect(self._on_backend_changed)
        self.rot_chk.toggled.connect(lambda _v: self._commit_identity_from_ui())
        self.mir_chk.toggled.connect(lambda _v: self._commit_identity_from_ui())

        # Selected Primitive Inspector
        self.sel_prim_box = QGroupBox("Selected Shape")
        self.sel_prim_form = QFormLayout(self.sel_prim_box)
        self.prim_stroke_w = QDoubleSpinBox()
        self.prim_stroke_w.setRange(0.0, 10.0)
        self.prim_stroke_w.setSingleStep(0.5)
        self.prim_stroke_style = QComboBox()
        self.prim_stroke_style.addItems(["solid", "dash", "dot"])
        self.prim_color_role = QComboBox()
        self.prim_color_role.addItems(["body", "accent", "muted", "pin"])
        self.prim_fill = QComboBox()
        self.prim_fill.addItems(["none", "body", "accent"])
        self.prim_text_edit = QLineEdit()
        self.prim_font_size = QDoubleSpinBox()
        self.prim_font_size.setRange(6.0, 36.0)
        self.prim_geom_fields: dict[str, QDoubleSpinBox] = {}
        for k in ("x", "y", "w", "h", "x1", "y1", "x2", "y2", "r", "rx", "ry", "start_deg", "span_deg"):
            sp = QDoubleSpinBox()
            sp.setRange(-2000.0, 2000.0)
            sp.setDecimals(1)
            sp.setSingleStep(1.0)
            sp.valueChanged.connect(lambda _v: self._commit_selected_prim())
            self.prim_geom_fields[k] = sp
            self.sel_prim_form.addRow(k.upper(), sp)
        self.sel_prim_form.addRow("Text", self.prim_text_edit)
        self.sel_prim_form.addRow("Font Size", self.prim_font_size)
        self.sel_prim_form.addRow("Stroke Width", self.prim_stroke_w)
        self.sel_prim_form.addRow("Stroke Style", self.prim_stroke_style)
        self.sel_prim_form.addRow("Color Role", self.prim_color_role)
        self.sel_prim_form.addRow("Fill", self.prim_fill)
        self.prim_text_edit.editingFinished.connect(self._commit_selected_prim)
        self.prim_font_size.valueChanged.connect(lambda _v: self._commit_selected_prim())
        self.prim_stroke_w.valueChanged.connect(lambda _v: self._commit_selected_prim())
        self.prim_stroke_style.currentTextChanged.connect(lambda _t: self._commit_selected_prim())
        self.prim_color_role.currentTextChanged.connect(lambda _t: self._commit_selected_prim())
        self.prim_fill.currentTextChanged.connect(lambda _t: self._commit_selected_prim())
        self.sel_prim_box.setVisible(False)
        lay.addWidget(self.sel_prim_box)

        # Selected Pin Inspector
        self.sel_pin_box = QGroupBox("Selected Pin")
        pf = QFormLayout(self.sel_pin_box)
        self.sp_id = QLineEdit()
        self.sp_name = QLineEdit()
        self.sp_x = QSpinBox()
        self.sp_x.setRange(-1000, 1000)
        self.sp_y = QSpinBox()
        self.sp_y.setRange(-1000, 1000)
        self.sp_orient = QComboBox()
        self.sp_orient.addItems(["left", "right", "top", "bottom"])
        self.sp_dir = QComboBox()
        self.sp_dir.addItems(["passive", "input", "output", "inout", "power"])
        self.sp_dom = QComboBox()
        self.sp_dom.addItems(["analog", "digital"])
        self.sp_width = QSpinBox()
        self.sp_width.setRange(1, 128)
        self.sp_msb = QSpinBox()
        self.sp_msb.setRange(0, 127)
        self.sp_lsb = QSpinBox()
        self.sp_lsb.setRange(0, 127)
        self.sp_show_name = QCheckBox("Show Pin Name")
        self.sp_show_num = QCheckBox("Show Pin Number")
        pf.addRow("Pin ID", self.sp_id)
        pf.addRow("Display Name", self.sp_name)
        xy = QHBoxLayout()
        xy.addWidget(self.sp_x)
        xy.addWidget(self.sp_y)
        pf.addRow("Position (X, Y)", xy)
        pf.addRow("Orientation", self.sp_orient)
        pf.addRow("Direction", self.sp_dir)
        pf.addRow("Domain", self.sp_dom)
        bus = QHBoxLayout()
        bus.addWidget(self.sp_width)
        bus.addWidget(self.sp_msb)
        bus.addWidget(self.sp_lsb)
        pf.addRow("W / MSB / LSB", bus)
        vis = QHBoxLayout()
        vis.addWidget(self.sp_show_name)
        vis.addWidget(self.sp_show_num)
        pf.addRow("Labels", vis)
        for ed in (self.sp_id, self.sp_name):
            ed.editingFinished.connect(self._commit_selected_pin)
        for sp in (self.sp_x, self.sp_y, self.sp_width, self.sp_msb, self.sp_lsb):
            sp.valueChanged.connect(lambda _v: self._commit_selected_pin())
        for cb in (self.sp_orient, self.sp_dir, self.sp_dom):
            cb.currentTextChanged.connect(lambda _t: self._commit_selected_pin())
        for chk in (self.sp_show_name, self.sp_show_num):
            chk.toggled.connect(lambda _v: self._commit_selected_pin())
        self.sel_pin_box.setVisible(False)
        lay.addWidget(self.sel_pin_box)

        # Elements / Layers list (every primitive & pin always selectable)
        el_box = QGroupBox("Elements (Draw Order)")
        el_lay = QVBoxLayout(el_box)
        self.elements_list = QListWidget()
        self.elements_list.setMaximumHeight(170)
        self.elements_list.setFont(QFont("Consolas", 9))
        self.elements_list.itemClicked.connect(self._on_element_clicked)
        el_lay.addWidget(self.elements_list)
        el_btns = QHBoxLayout()
        for txt, fn in (
            ("Up", lambda: self.reorder_selected("forward")),
            ("Down", lambda: self.reorder_selected("backward")),
            ("Dup", self.duplicate_selected),
            ("Delete", self.delete_selected),
            ("Fit BBox", self._fit_bbox_action),
        ):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            el_btns.addWidget(b)
        el_lay.addLayout(el_btns)
        lay.addWidget(el_box)
        lay.addStretch(1)

        scroll.setWidget(w)
        return scroll

    def _build_pins_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        hdr = QHBoxLayout()
        hdr.addWidget(QLabel("Pin Definitions"))
        hdr.addStretch(1)
        add_btn = QPushButton("+ Add Pin")
        add_btn.clicked.connect(lambda: self.add_pin(_pin_dict(
            f"P{len(self.sym.get('pins', [])) + 1}",
            f"P{len(self.sym.get('pins', [])) + 1}",
            -40, 0, "left", "passive",
            "digital" if self.sym.get("domain") == "digital" else "analog",
        )))
        arr_btn = QPushButton("Auto-Arrange")
        arr_btn.setToolTip("Evenly distribute left/right pins along body")
        arr_btn.clicked.connect(self.auto_arrange_pins)
        rem_btn = QPushButton("Remove")
        rem_btn.clicked.connect(self._remove_selected_pin_row)
        hdr.addWidget(add_btn)
        hdr.addWidget(arr_btn)
        hdr.addWidget(rem_btn)
        lay.addLayout(hdr)

        self.pins_tbl = QTableWidget(0, 10)
        self.pins_tbl.setHorizontalHeaderLabels(["ID", "Name", "X", "Y", "Orient", "Dir", "Domain", "W", "MSB", "LSB"])
        self.pins_tbl.verticalHeader().setVisible(False)
        self.pins_tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.pins_tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.pins_tbl.itemChanged.connect(lambda _it: self._commit_pins_from_table())
        self.pins_tbl.itemSelectionChanged.connect(self._on_pin_table_selected)
        lay.addWidget(self.pins_tbl, stretch=1)
        return w

    def _build_simulation_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        w = QWidget()
        lay = QVBoxLayout(w)

        # Engine summary + quick base selector
        top_box = QGroupBox("Simulation Engine Binding")
        tl = QHBoxLayout(top_box)
        self.engine_badge = QLabel("ngspice · Primitive")
        self.engine_badge.setStyleSheet(
            "color: #80ed99; background: #102418; border: 1px solid #245c38; "
            "padding: 3px 8px; border-radius: 4px; font-weight: bold;"
        )
        tl.addWidget(self.engine_badge)
        tl.addStretch(1)
        change_base = QPushButton("Choose Base Generic...")
        change_base.clicked.connect(self.choose_base_component)
        tl.addWidget(change_base)
        lay.addWidget(top_box)

        # Group 1: ngspice_primitive / ngspice_model
        self.grp_model = QGroupBox("ngspice Primitive / .model Card")
        mf = QFormLayout(self.grp_model)
        self.b_card_edit = QLineEdit()
        self.b_model_name_edit = QLineEdit()
        self.b_model_type_combo = QComboBox()
        self.b_model_type_combo.setEditable(True)
        self.b_model_type_combo.addItems(list(SPICE_MODEL_TYPES))
        self.b_model_file_edit = QLineEdit()
        mb_btn = QPushButton("Browse...")
        mb_btn.clicked.connect(lambda: self._browse_model_file("spice", self.b_model_file_edit))
        mrow = QHBoxLayout()
        mrow.addWidget(self.b_model_file_edit, stretch=1)
        mrow.addWidget(mb_btn)
        self.b_inline_model_edit = QPlainTextEdit()
        self.b_inline_model_edit.setMaximumHeight(68)
        self.b_inline_model_edit.setFont(QFont("Consolas", 9))
        self.b_inline_model_edit.setPlaceholderText("e.g. .model MY_DIODE D(Is=1e-12 Rs=0.5 Bv=5.1)")
        apply_im_btn = QPushButton("Sync .model Parameters to Parameters Tab")
        apply_im_btn.clicked.connect(self._sync_inline_model_to_params)

        tok_row = QHBoxLayout()
        for tok in ("{REF}", "{VALUE}", "{MODEL}", "{PARAMS}"):
            tb = QPushButton(tok)
            tb.setStyleSheet("font-size: 9px; padding: 2px 5px;")
            tb.clicked.connect(lambda _c, t=tok: (self.b_card_edit.insert(t), self._commit_binding_from_ui()))
            tok_row.addWidget(tb)
        tok_row.addStretch(1)

        mf.addRow("Card Template", self.b_card_edit)
        mf.addRow("Insert Token", tok_row)
        mf.addRow("Model Name", self.b_model_name_edit)
        mf.addRow("SPICE Model Type", self.b_model_type_combo)
        mf.addRow("Model File", mrow)
        mf.addRow("Inline .model", self.b_inline_model_edit)
        mf.addRow("", apply_im_btn)
        for ed in (self.b_card_edit, self.b_model_name_edit, self.b_model_file_edit):
            ed.editingFinished.connect(self._commit_binding_from_ui)
        self.b_model_type_combo.currentTextChanged.connect(lambda _t: self._commit_binding_from_ui())
        self.b_inline_model_edit.textChanged.connect(self._on_inline_model_edited)
        lay.addWidget(self.grp_model)

        # Group 2: ngspice_subckt
        self.grp_subckt = QGroupBox("ngspice Subcircuit (.subckt)")
        sf = QFormLayout(self.grp_subckt)
        self.b_subckt_name_edit = QLineEdit()
        self.b_subckt_file_edit = QLineEdit()
        sb_btn = QPushButton("Browse...")
        sb_btn.clicked.connect(lambda: self._browse_model_file("spice", self.b_subckt_file_edit))
        srow = QHBoxLayout()
        srow.addWidget(self.b_subckt_file_edit, stretch=1)
        srow.addWidget(sb_btn)
        self.b_pin_order_edit = QLineEdit()
        self.b_pin_order_edit.setPlaceholderText("e.g. IN+, IN-, VCC+, VCC-, OUT")
        sync_po_btn = QPushButton("Sync from Pins")
        sync_po_btn.clicked.connect(self._sync_pin_order_from_pins)
        po_row = QHBoxLayout()
        po_row.addWidget(self.b_pin_order_edit, stretch=1)
        po_row.addWidget(sync_po_btn)
        detect_sp_btn = QPushButton("Auto-Detect .subckt Ports & Params")
        detect_sp_btn.clicked.connect(self.auto_detect_subckt_ports)
        self.b_inline_subckt_edit = QPlainTextEdit()
        self.b_inline_subckt_edit.setMaximumHeight(110)
        self.b_inline_subckt_edit.setFont(QFont("Consolas", 9))
        self.b_inline_subckt_edit.setPlaceholderText(".subckt NAME pin1 pin2\n...\n.ends NAME")
        sf.addRow("Subckt Name", self.b_subckt_name_edit)
        sf.addRow("Subckt File", srow)
        sf.addRow("Pin Order", po_row)
        sf.addRow("", detect_sp_btn)
        sf.addRow("Inline .subckt", self.b_inline_subckt_edit)
        for ed in (self.b_subckt_name_edit, self.b_subckt_file_edit, self.b_pin_order_edit):
            ed.editingFinished.connect(self._commit_binding_from_ui)
        self.b_inline_subckt_edit.textChanged.connect(self._on_inline_subckt_edited)
        lay.addWidget(self.grp_subckt)

        # Group 3: verilator_dcosim
        self.grp_verilog = QGroupBox("Verilator Co-Simulation (d_cosim)")
        vf = QVBoxLayout(self.grp_verilog)
        vform = QFormLayout()
        self.b_top_mod_edit = QLineEdit()
        self.b_v_files_edit = QLineEdit()
        self.b_v_files_edit.setPlaceholderText("comma-separated workspace-relative paths")
        vb_btn = QPushButton("Browse...")
        vb_btn.clicked.connect(self._browse_verilog_source)
        vrow = QHBoxLayout()
        vrow.addWidget(self.b_v_files_edit, stretch=1)
        vrow.addWidget(vb_btn)
        self.b_clk_hz_edit = QLineEdit()
        self.b_clk_hz_edit.setPlaceholderText("e.g. 1e6 (optional timestep hint)")
        detect_v_btn = QPushButton("Auto-Detect Verilog Ports & Params (Verilator)")
        detect_v_btn.clicked.connect(self.auto_detect_verilog_ports)
        vform.addRow("Top Module", self.b_top_mod_edit)
        vform.addRow("Source Files", vrow)
        vform.addRow("Clock Hint (Hz)", self.b_clk_hz_edit)
        vform.addRow("", detect_v_btn)
        vf.addLayout(vform)
        for ed in (self.b_top_mod_edit, self.b_v_files_edit, self.b_clk_hz_edit):
            ed.editingFinished.connect(self._commit_binding_from_ui)

        # Bridge presets for mixed-signal Verilog blocks
        brg_hdr = QHBoxLayout()
        brg_hdr.addWidget(QLabel("Logic-Analog Bridge Preset:"))
        self.b_bridge_preset = QComboBox()
        self.b_bridge_preset.addItem("(Workspace default)", "")
        for name in BRIDGE_PRESETS:
            self.b_bridge_preset.addItem(name, name)
        self.b_bridge_preset.currentIndexChanged.connect(self._apply_bridge_preset)
        brg_hdr.addWidget(self.b_bridge_preset, stretch=1)
        vf.addLayout(brg_hdr)

        pm_hdr = QHBoxLayout()
        pm_hdr.addWidget(QLabel("Port Map (pin_id <-> port_name[msb:lsb])"))
        pm_hdr.addStretch(1)
        add_pm = QPushButton("+ Row")
        add_pm.clicked.connect(self._add_port_map_row)
        del_pm = QPushButton("- Row")
        del_pm.clicked.connect(self._remove_port_map_row)
        pm_hdr.addWidget(add_pm)
        pm_hdr.addWidget(del_pm)
        vf.addLayout(pm_hdr)

        self.port_map_tbl = QTableWidget(0, 4)
        self.port_map_tbl.setMaximumHeight(130)
        self.port_map_tbl.setHorizontalHeaderLabels(["Pin ID", "Port Name", "MSB", "LSB"])
        self.port_map_tbl.verticalHeader().setVisible(False)
        self.port_map_tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.port_map_tbl.itemChanged.connect(lambda _it: self._commit_binding_from_ui())
        vf.addWidget(self.port_map_tbl)

        self.b_inline_v_edit = QPlainTextEdit()
        self.b_inline_v_edit.setMaximumHeight(96)
        self.b_inline_v_edit.setFont(QFont("Consolas", 9))
        self.b_inline_v_edit.setPlaceholderText("Optional inline Verilog/SystemVerilog source")
        self.b_inline_v_edit.textChanged.connect(self._on_inline_verilog_edited)
        vf.addWidget(QLabel("Inline Verilog Source (optional):"))
        vf.addWidget(self.b_inline_v_edit)
        lay.addWidget(self.grp_verilog)

        # Live Netlist Preview
        pv_box = QGroupBox("Live Engine Netlist Preview")
        pvl = QVBoxLayout(pv_box)
        self.netlist_preview = QPlainTextEdit()
        self.netlist_preview.setReadOnly(True)
        self.netlist_preview.setMaximumHeight(150)
        self.netlist_preview.setFont(QFont("Consolas", 9))
        pvl.addWidget(self.netlist_preview)
        lay.addWidget(pv_box)
        lay.addStretch(1)

        scroll.setWidget(w)
        return scroll

    def _build_params_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        tip = QLabel(
            "Define custom parameters editable in the Schematic Inspector and passed to ngspice or Verilator. "
            "Use 'Add Engine Parameter...' to browse real parameters supported by the base component."
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #9fb0c7; font-size: 10px;")
        lay.addWidget(tip)

        hdr = QHBoxLayout()
        add_eng_btn = QPushButton("+ Add Engine Parameter...")
        add_eng_btn.setStyleSheet(
            "QPushButton { background: #1f5f8b; border: 1px solid #4cc9f0; color: #ffffff; font-weight: bold; }"
        )
        add_eng_btn.clicked.connect(self.add_engine_parameters)
        add_p = QPushButton("+ Custom")
        add_p.clicked.connect(self._add_param_row)
        del_p = QPushButton("Remove")
        del_p.clicked.connect(self._remove_param_row)
        hdr.addWidget(add_eng_btn)
        hdr.addWidget(add_p)
        hdr.addWidget(del_p)
        hdr.addStretch(1)
        lay.addLayout(hdr)

        self.params_tbl = QTableWidget(0, 6)
        self.params_tbl.setHorizontalHeaderLabels(["Name", "Type", "Default", "Unit", "Show", "Description"])
        self.params_tbl.verticalHeader().setVisible(False)
        self.params_tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.params_tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.params_tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.params_tbl.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.params_tbl.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.params_tbl.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.params_tbl.itemChanged.connect(lambda _it: self._commit_params_from_table())
        lay.addWidget(self.params_tbl, stretch=1)
        return w

    # ---- State / Undo ----

    def _push_change(self, mutator: Callable[[dict[str, Any]], None], text: str) -> None:
        before = copy.deepcopy(self.sym)
        after = copy.deepcopy(self.sym)
        mutator(after)
        recompute_symbol_bbox(after)
        if after == before:
            return
        self.undo_stack.push(ReplaceSymbolDocCommand(self, before, after, text))

    def _apply_sym_snapshot(self, sym: dict[str, Any]) -> None:
        self.sym = sym
        n_prims = len(sym.get("primitives", []))
        n_pins = len(sym.get("pins", []))
        self.scene.selected_prim_indices = {i for i in self.scene.selected_prim_indices if 0 <= i < n_prims}
        self.scene.selected_pin_indices = {i for i in self.scene.selected_pin_indices if 0 <= i < n_pins}
        self._refresh_all_fields()
        self.scene.update()
        self._update_title()

    def _set_tool(self, mode: str) -> None:
        self.scene.set_mode(mode)
        for m, act in self._tool_actions.items():
            act.setChecked(m == mode)
        btn = self._tool_buttons.get(mode)
        if btn is not None:
            btn.setChecked(True)
        self.statusBar().showMessage(f"Tool: {mode.capitalize()}" + (" — click vertices, double-click or right-click to finish" if mode in ("polygon", "polyline") else ""))

    def _toggle_snap(self) -> None:
        self.snap_act.setChecked(not self.snap_act.isChecked())

    def _set_snap(self, enabled: bool) -> None:
        self.scene.snap_enabled = enabled
        self.statusBar().showMessage(f"Snap to grid: {'ON' if enabled else 'OFF'}")

    def _on_grid_changed(self) -> None:
        g = int(self.grid_combo.currentData() or 10)
        self.scene.grid_size = g
        self.scene.update()

    def _on_cursor_moved(self, x: int, y: int) -> None:
        self.coord_lbl.setText(f"X: {x}  Y: {y}")

    def apply_template(self, kind: str) -> None:
        tmpl = make_symbol_template(kind, sym_id=self.sym.get("id", ""), name=self.sym.get("name", ""))
        self.scene.selected_prim_indices.clear()
        self.scene.selected_pin_indices.clear()
        self._push_change(lambda d: (d.clear(), d.update(tmpl)), f"Apply {kind} template")

    def choose_base_component(self) -> None:
        dlg = BaseComponentDialog(str(self.sym.get("base_symbol_id", "")), self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.selected_symbol:
            return
        base = dlg.selected_symbol
        copy_shape = dlg.copy_shape_chk.isChecked()
        copy_binding = dlg.copy_binding_chk.isChecked()

        def _mut(d: dict[str, Any]) -> None:
            d["base_symbol_id"] = base["id"]
            if copy_shape:
                d["primitives"] = copy.deepcopy(base.get("primitives", []))
                d["pins"] = copy.deepcopy(base.get("pins", []))
                d["allow_rotate"] = bool(base.get("allow_rotate", True))
                d["allow_mirror"] = bool(base.get("allow_mirror", True))
            if copy_binding:
                d["domain"] = base.get("domain", d.get("domain", "analog"))
                d["backend"] = base.get("backend", d.get("backend", "ngspice_primitive"))
                d["ref_prefix"] = base.get("ref_prefix", d.get("ref_prefix", "U"))
                d["category"] = base.get("category", d.get("category", ""))
                d["binding"] = copy.deepcopy(base.get("binding", {}))
                if base.get("params"):
                    d["params"] = copy.deepcopy(base["params"])
        self.scene.selected_prim_indices.clear()
        self.scene.selected_pin_indices.clear()
        self._push_change(_mut, f"Base on {base.get('name', base['id'])}")
        self.view.fit_symbol(self.sym)
        self.statusBar().showMessage(f"Derived from generic base '{base.get('name')}' ({base.get('id')})")

    def add_engine_parameters(self) -> None:
        dlg = EngineParamPickerDialog(self.sym, self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.selected_params:
            return

        def _mut(d: dict[str, Any]) -> None:
            params = d.setdefault("params", [])
            existing = {str(p.get("name", "")).lower(): i for i, p in enumerate(params)}
            for pr in dlg.selected_params:
                key = str(pr.get("name", "")).lower()
                if key not in existing:
                    params.append(copy.deepcopy(pr))
                    existing[key] = len(params) - 1
            self._sync_model_card_from_params_dict(d)
        self._push_change(_mut, "Add Engine Parameters")

    def add_primitive(self, prim: dict[str, Any]) -> None:
        self._push_change(lambda d: d.setdefault("primitives", []).append(prim), "Add Shape")

    def add_pin(self, pin: dict[str, Any]) -> None:
        self._push_change(lambda d: d.setdefault("pins", []).append(pin), "Add Pin")

    def delete_selected(self) -> None:
        if not self.scene.selected_pin_indices and not self.scene.selected_prim_indices:
            return
        pin_idxs = sorted(self.scene.selected_pin_indices, reverse=True)
        prim_idxs = sorted(self.scene.selected_prim_indices, reverse=True)
        self.scene.selected_pin_indices.clear()
        self.scene.selected_prim_indices.clear()

        def _mut(d: dict[str, Any]) -> None:
            for idx in pin_idxs:
                if 0 <= idx < len(d.get("pins", [])):
                    d["pins"].pop(idx)
            for idx in prim_idxs:
                if 0 <= idx < len(d.get("primitives", [])):
                    d["primitives"].pop(idx)
        self._push_change(_mut, "Delete Selection")

    def duplicate_selected(self) -> None:
        if not self.scene.selected_prim_indices and not self.scene.selected_pin_indices:
            return
        step = max(10, self.scene.grid_size)
        prim_idxs = sorted(self.scene.selected_prim_indices)
        pin_idxs = sorted(self.scene.selected_pin_indices)
        new_prims: set[int] = set()
        new_pins: set[int] = set()

        def _mut(d: dict[str, Any]) -> None:
            prims = d.setdefault("primitives", [])
            for idx in prim_idxs:
                if 0 <= idx < len(prims):
                    cp = copy.deepcopy(prims[idx])
                    _translate_prim(cp, step, step)
                    new_prims.add(len(prims))
                    prims.append(cp)
            pins = d.setdefault("pins", [])
            used = {str(p.get("id", "")) for p in pins}
            for idx in pin_idxs:
                if 0 <= idx < len(pins):
                    cp = copy.deepcopy(pins[idx])
                    base = cp["id"]
                    n = 2
                    while f"{base}_{n}" in used:
                        n += 1
                    cp["id"] = f"{base}_{n}"
                    cp["name"] = cp["id"]
                    used.add(cp["id"])
                    cp["x"] = int(cp["x"]) + step
                    cp["y"] = int(cp["y"]) + step
                    new_pins.add(len(pins))
                    pins.append(cp)
        self._push_change(_mut, "Duplicate Selection")
        self.scene.selected_prim_indices = new_prims
        self.scene.selected_pin_indices = new_pins
        self._refresh_selection_inspector()
        self.scene.update()

    def copy_selected(self) -> None:
        self._clipboard = [
            copy.deepcopy(self.sym["primitives"][i])
            for i in sorted(self.scene.selected_prim_indices)
            if 0 <= i < len(self.sym.get("primitives", []))
        ]
        if self._clipboard:
            self.statusBar().showMessage(f"Copied {len(self._clipboard)} shape(s)")

    def paste_clipboard(self) -> None:
        if not self._clipboard:
            return
        new_idxs: set[int] = set()

        def _mut(d: dict[str, Any]) -> None:
            prims = d.setdefault("primitives", [])
            for item in self._clipboard:
                cp = copy.deepcopy(item)
                _translate_prim(cp, 10, 10)
                new_idxs.add(len(prims))
                prims.append(cp)
        self._push_change(_mut, "Paste Shapes")
        self.scene.selected_prim_indices = new_idxs
        self.scene.selected_pin_indices.clear()
        self._refresh_selection_inspector()
        self.scene.update()

    def nudge_selected(self, dx: int, dy: int) -> None:
        if not self.scene.selected_prim_indices and not self.scene.selected_pin_indices:
            return
        p_idxs = set(self.scene.selected_prim_indices)
        pin_idxs = set(self.scene.selected_pin_indices)

        def _mut(d: dict[str, Any]) -> None:
            for i in p_idxs:
                if 0 <= i < len(d.get("primitives", [])):
                    _translate_prim(d["primitives"][i], dx, dy)
            for i in pin_idxs:
                if 0 <= i < len(d.get("pins", [])):
                    d["pins"][i]["x"] = int(d["pins"][i]["x"]) + dx
                    d["pins"][i]["y"] = int(d["pins"][i]["y"]) + dy
        self._push_change(_mut, "Nudge Selection")

    def transform_selected(self, mode: str) -> None:
        p_idxs = set(self.scene.selected_prim_indices)
        pin_idxs = set(self.scene.selected_pin_indices)
        if not p_idxs and not pin_idxs:
            return
        sel_prims = [self.sym["primitives"][i] for i in p_idxs if 0 <= i < len(self.sym.get("primitives", []))]
        sel_pins = [self.sym["pins"][i] for i in pin_idxs if 0 <= i < len(self.sym.get("pins", []))]
        x0, y0, x1, y1 = symbol_primitives_bounds(sel_prims, sel_pins)
        cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
        if len(sel_prims) + len(sel_pins) == 1:
            cx, cy = round(cx / 5.0) * 5.0, round(cy / 5.0) * 5.0

        orient_rot = {"left": "top", "top": "right", "right": "bottom", "bottom": "left"}
        orient_fh = {"left": "right", "right": "left", "top": "top", "bottom": "bottom"}
        orient_fv = {"top": "bottom", "bottom": "top", "left": "left", "right": "right"}

        def _mut(d: dict[str, Any]) -> None:
            for i in p_idxs:
                if 0 <= i < len(d.get("primitives", [])):
                    _transform_prim(d["primitives"][i], cx, cy, mode)
            for i in pin_idxs:
                if 0 <= i < len(d.get("pins", [])):
                    pin = d["pins"][i]
                    nx, ny = _transform_point(float(pin["x"]), float(pin["y"]), cx, cy, mode)
                    pin["x"], pin["y"] = int(round(nx)), int(round(ny))
                    ori = str(pin.get("orientation", "left"))
                    if mode == "rot90":
                        pin["orientation"] = orient_rot.get(ori, ori)
                    elif mode == "flip_h":
                        pin["orientation"] = orient_fh.get(ori, ori)
                    elif mode == "flip_v":
                        pin["orientation"] = orient_fv.get(ori, ori)
        self._push_change(_mut, f"Transform ({mode})")

    def reorder_selected(self, where: str) -> None:
        if len(self.scene.selected_prim_indices) != 1:
            return
        idx = next(iter(self.scene.selected_prim_indices))
        prims = self.sym.get("primitives", [])
        if not (0 <= idx < len(prims)):
            return
        new_idx = idx
        if where == "front":
            new_idx = len(prims) - 1
        elif where == "back":
            new_idx = 0
        elif where == "forward":
            new_idx = min(len(prims) - 1, idx + 1)
        elif where == "backward":
            new_idx = max(0, idx - 1)
        if new_idx == idx:
            return

        def _mut(d: dict[str, Any]) -> None:
            item = d["primitives"].pop(idx)
            d["primitives"].insert(new_idx, item)
        self.scene.selected_prim_indices = {new_idx}
        self._push_change(_mut, f"Reorder ({where})")

    def auto_arrange_pins(self) -> None:
        pins = self.sym.get("pins", [])
        if not pins:
            return

        def _mut(d: dict[str, Any]) -> None:
            ps = d.get("pins", [])
            left = [p for p in ps if p.get("direction") in ("input", "passive") and p.get("orientation") != "right"]
            right = [p for p in ps if p not in left]
            for side, x, orient in ((left, -40, "left"), (right, 40, "right")):
                n = len(side)
                for i, p in enumerate(side):
                    p["x"] = x
                    p["y"] = -((n - 1) * 10) + i * 20
                    p["orientation"] = orient
        self._push_change(_mut, "Auto-Arrange Pins")

    def _fit_bbox_action(self) -> None:
        recompute_symbol_bbox(self.sym)
        self.scene.update()
        self.view.fit_symbol(self.sym)

    def _edit_selected_text(self) -> None:
        if len(self.scene.selected_prim_indices) != 1:
            return
        idx = next(iter(self.scene.selected_prim_indices))
        prims = self.sym.get("primitives", [])
        if not (0 <= idx < len(prims)):
            self.scene.selected_prim_indices.discard(idx)
            return
        prim = prims[idx]
        if prim.get("type") != "text":
            return
        txt, ok = QInputDialog.getText(self, "Edit Text", "Text:", text=str(prim.get("text", "")))
        if ok:
            self._push_change(lambda d: d["primitives"][idx].__setitem__("text", txt), "Edit Text")

    def _insert_vertex_near(self, prim_idx: int, x: float, y: float) -> None:
        prim = self.sym["primitives"][prim_idx]
        pts = prim.get("points", [])
        if len(pts) < 2:
            return
        closed = prim.get("type") == "polygon"
        n = len(pts) if closed else len(pts) - 1
        best_i, best_d = 0, float("inf")
        for i in range(n):
            p1, p2 = pts[i], pts[(i + 1) % len(pts)]
            dist = _point_to_seg_dist(x, y, float(p1["x"]), float(p1["y"]), float(p2["x"]), float(p2["y"]))
            if dist < best_d:
                best_d, best_i = dist, i + 1
        sx, sy = self.scene._snap_pos(x, y)
        self._push_change(lambda d: d["primitives"][prim_idx]["points"].insert(best_i, {"x": sx, "y": sy}), "Insert Vertex")

    def _show_canvas_context_menu(self, screen_pos, scene_pos: QPointF) -> None:
        menu = QMenu(self)
        prims = self.sym.get("primitives", [])
        pins = self.sym.get("pins", [])
        self.scene.selected_prim_indices = {i for i in self.scene.selected_prim_indices if 0 <= i < len(prims)}
        self.scene.selected_pin_indices = {i for i in self.scene.selected_pin_indices if 0 <= i < len(pins)}
        has_sel = bool(self.scene.selected_prim_indices or self.scene.selected_pin_indices)
        if len(self.scene.selected_prim_indices) == 1:
            pidx = next(iter(self.scene.selected_prim_indices))
            if prims[pidx].get("type") == "text":
                menu.addAction("Edit Text...", self._edit_selected_text)
            if prims[pidx].get("type") in ("polygon", "polyline"):
                menu.addAction("Insert Vertex Here", lambda: self._insert_vertex_near(pidx, scene_pos.x(), scene_pos.y()))
                pts = prims[pidx].get("points", [])
                min_pts = 3 if prims[pidx].get("type") == "polygon" else 2
                if len(pts) > min_pts:
                    nearest = min(range(len(pts)), key=lambda i: math.hypot(scene_pos.x() - pts[i]["x"], scene_pos.y() - pts[i]["y"]))
                    menu.addAction("Remove Nearest Vertex", lambda: self._push_change(lambda d: d["primitives"][pidx]["points"].pop(nearest), "Remove Vertex"))
            menu.addSeparator()
        if has_sel:
            menu.addAction("Duplicate\tCtrl+D", self.duplicate_selected)
            menu.addAction("Rotate 90 deg\tR", lambda: self.transform_selected("rot90"))
            menu.addAction("Flip Horizontal\tH", lambda: self.transform_selected("flip_h"))
            menu.addAction("Flip Vertical\tV", lambda: self.transform_selected("flip_v"))
            menu.addSeparator()
            if len(self.scene.selected_prim_indices) == 1:
                menu.addAction("Bring to Front", lambda: self.reorder_selected("front"))
                menu.addAction("Send to Back", lambda: self.reorder_selected("back"))
                menu.addSeparator()
            menu.addAction("Delete\tDel", self.delete_selected)
        else:
            menu.addAction("Paste\tCtrl+V", self.paste_clipboard).setEnabled(bool(self._clipboard))
            menu.addAction("Fit View\tF", lambda: self.view.fit_symbol(self.sym))
            menu.addAction("Choose Base Generic Component...", self.choose_base_component)
        menu.exec(screen_pos)

    # ---- UI sync ----

    def _refresh_all_fields(self) -> None:
        self._loading_ui = True
        try:
            base_id = str(self.sym.get("base_symbol_id", ""))
            base_sym = find_builtin_by_id(base_id) if base_id else None
            self.base_lbl.setText(f"{base_sym['name']} ({base_id})" if base_sym else (base_id or "Custom (none)"))

            self.id_edit.setText(str(self.sym.get("id", "")))
            self.name_edit.setText(str(self.sym.get("name", "")))
            self.cat_edit.setText(str(self.sym.get("category", "")))
            self.prefix_edit.setText(str(self.sym.get("ref_prefix", "U")))
            self.desc_edit.setText(str(self.sym.get("description", "")))
            self.tags_edit.setText(", ".join(str(t) for t in self.sym.get("tags", [])))
            self.domain_combo.setCurrentText(str(self.sym.get("domain", "analog")))
            backend = str(self.sym.get("backend", "ngspice_primitive"))
            self.backend_combo.setCurrentText(backend)
            self.rot_chk.setChecked(bool(self.sym.get("allow_rotate", True)))
            self.mir_chk.setChecked(bool(self.sym.get("allow_mirror", True)))

            # Engine badge
            badge_map = {
                "ngspice_primitive": ("ngspice · Primitive", "#80ed99", "#102418", "#245c38"),
                "ngspice_model": ("ngspice · .model", "#56cfe1", "#10202e", "#1e425d"),
                "ngspice_subckt": ("ngspice · .subckt", "#ffd166", "#261f0d", "#6b5219"),
                "verilator_dcosim": ("Verilator · d_cosim", "#c77dff", "#1f1233", "#4c2882"),
            }
            btxt, bfg, bbg, bbd = badge_map.get(backend, (backend, "#d9e1ec", "#1a2433", "#36455a"))
            self.engine_badge.setText(btxt)
            self.engine_badge.setStyleSheet(
                f"color: {bfg}; background: {bbg}; border: 1px solid {bbd}; "
                "padding: 3px 8px; border-radius: 4px; font-weight: bold;"
            )

            # Pins table
            pins = self.sym.get("pins", [])
            self.pins_tbl.setRowCount(len(pins))
            for r, p in enumerate(pins):
                vals = [
                    str(p.get("id", "")),
                    str(p.get("name", "")),
                    str(int(p.get("x", 0))),
                    str(int(p.get("y", 0))),
                    str(p.get("orientation", "left")),
                    str(p.get("direction", "passive")),
                    str(p.get("domain", "analog")),
                    str(int(p.get("width", 1))),
                    str(int(p.get("msb", 0))),
                    str(int(p.get("lsb", 0))),
                ]
                for c, v in enumerate(vals):
                    self.pins_tbl.setItem(r, c, QTableWidgetItem(v))

            # Binding visibility & values
            b = self.sym.get("binding", {})
            self.grp_model.setVisible(backend in ("ngspice_primitive", "ngspice_model"))
            self.grp_subckt.setVisible(backend == "ngspice_subckt")
            self.grp_verilog.setVisible(backend == "verilator_dcosim")

            self.b_card_edit.setText(str(b.get("card_template", "")))
            self.b_model_name_edit.setText(str(b.get("model_name", "")))
            self.b_model_file_edit.setText(str(b.get("model_file", "")))
            im = str(b.get("inline_model", ""))
            self.b_inline_model_edit.setPlainText(im)
            _, mtype, _ = parse_spice_model_card(im)
            if mtype:
                self.b_model_type_combo.setCurrentText(mtype)

            self.b_subckt_name_edit.setText(str(b.get("subckt_name", "")))
            self.b_subckt_file_edit.setText(str(b.get("subckt_file", "")))
            self.b_pin_order_edit.setText(", ".join(str(x) for x in b.get("pin_order", [])))
            self.b_inline_subckt_edit.setPlainText(str(b.get("inline_subckt", "")))

            self.b_top_mod_edit.setText(str(b.get("top_module", "")))
            self.b_v_files_edit.setText(", ".join(str(x) for x in b.get("source_files", [])))
            self.b_clk_hz_edit.setText(str(b.get("clk_hint_hz", 0.0) or ""))
            self.b_inline_v_edit.setPlainText(str(b.get("inline_source", "")))
            pmap = b.get("port_map", [])
            self.port_map_tbl.setRowCount(len(pmap))
            for r, m in enumerate(pmap):
                self.port_map_tbl.setItem(r, 0, QTableWidgetItem(str(m.get("pin_id", ""))))
                self.port_map_tbl.setItem(r, 1, QTableWidgetItem(str(m.get("port_name", ""))))
                self.port_map_tbl.setItem(r, 2, QTableWidgetItem(str(int(m.get("msb", 0)))))
                self.port_map_tbl.setItem(r, 3, QTableWidgetItem(str(int(m.get("lsb", 0)))))

            # Params table
            params = self.sym.get("params", [])
            self.params_tbl.setRowCount(len(params))
            for r, pr in enumerate(params):
                self.params_tbl.setItem(r, 0, QTableWidgetItem(str(pr.get("name", ""))))
                self.params_tbl.setItem(r, 1, QTableWidgetItem(str(pr.get("type", "string"))))
                self.params_tbl.setItem(r, 2, QTableWidgetItem(str(pr.get("default", ""))))
                self.params_tbl.setItem(r, 3, QTableWidgetItem(str(pr.get("unit", ""))))
                self.params_tbl.setItem(r, 4, QTableWidgetItem("true" if pr.get("show_on_schematic", True) else "false"))
                self.params_tbl.setItem(r, 5, QTableWidgetItem(str(pr.get("description", ""))))

            # Elements list
            self.elements_list.clear()
            for i, pr in enumerate(self.sym.get("primitives", [])):
                it = QListWidgetItem(_prim_summary(pr, i))
                it.setData(Qt.ItemDataRole.UserRole, ("prim", i))
                self.elements_list.addItem(it)
            for i, p in enumerate(pins):
                it = QListWidgetItem(f"Pin: {p.get('id')} ({p.get('name')}) [{p.get('x')},{p.get('y')}]")
                it.setForeground(QColor("#56cfe1") if p.get("domain") == "analog" else QColor("#80ed99"))
                it.setData(Qt.ItemDataRole.UserRole, ("pin", i))
                self.elements_list.addItem(it)

            self.netlist_preview.setPlainText(generate_netlist_preview(self.sym))
        finally:
            self._loading_ui = False

        self._refresh_selection_inspector()
        self._update_mapping_status()
        self.scene.update()

    def _refresh_selection_inspector(self) -> None:
        self._loading_ui = True
        try:
            prims = self.sym.get("primitives", [])
            pins = self.sym.get("pins", [])
            show_prim = len(self.scene.selected_prim_indices) == 1 and not self.scene.selected_pin_indices
            show_pin = len(self.scene.selected_pin_indices) == 1 and not self.scene.selected_prim_indices
            self.sel_prim_box.setVisible(show_prim)
            self.sel_pin_box.setVisible(show_pin)

            if show_prim:
                idx = next(iter(self.scene.selected_prim_indices))
                if 0 <= idx < len(prims):
                    pr = prims[idx]
                    ptype = str(pr.get("type", "line"))
                    self.sel_prim_box.setTitle(f"Selected Shape: {ptype.capitalize()} #{idx + 1}")
                    visible_keys = {
                        "line": {"x1", "y1", "x2", "y2"},
                        "rect": {"x", "y", "w", "h"},
                        "circle": {"x", "y", "r"},
                        "ellipse": {"x", "y", "rx", "ry"},
                        "arc": {"x", "y", "r", "start_deg", "span_deg"},
                        "text": {"x", "y"},
                    }.get(ptype, set())
                    for k, sp in self.prim_geom_fields.items():
                        vis = k in visible_keys
                        lbl = self.sel_prim_form.labelForField(sp)
                        sp.setVisible(vis)
                        if lbl is not None:
                            lbl.setVisible(vis)
                        if vis:
                            sp.setValue(float(pr.get(k, 0.0)))
                    is_txt = ptype == "text"
                    for w in (self.prim_text_edit, self.prim_font_size):
                        w.setVisible(is_txt)
                        lbl = self.sel_prim_form.labelForField(w)
                        if lbl is not None:
                            lbl.setVisible(is_txt)
                    if is_txt:
                        self.prim_text_edit.setText(str(pr.get("text", "")))
                        self.prim_font_size.setValue(float(pr.get("font_size", 9.0)))
                    self.prim_stroke_w.setValue(float(pr.get("stroke_width", 1.5)))
                    self.prim_stroke_style.setCurrentText(str(pr.get("stroke_style", "solid")))
                    self.prim_color_role.setCurrentText(str(pr.get("color_role", "body")))
                    self.prim_fill.setCurrentText(str(pr.get("fill", "none")))

            if show_pin:
                idx = next(iter(self.scene.selected_pin_indices))
                if 0 <= idx < len(pins):
                    p = pins[idx]
                    self.sp_id.setText(str(p.get("id", "")))
                    self.sp_name.setText(str(p.get("name", "")))
                    self.sp_x.setValue(int(p.get("x", 0)))
                    self.sp_y.setValue(int(p.get("y", 0)))
                    self.sp_orient.setCurrentText(str(p.get("orientation", "left")))
                    self.sp_dir.setCurrentText(str(p.get("direction", "passive")))
                    self.sp_dom.setCurrentText(str(p.get("domain", "analog")))
                    self.sp_width.setValue(int(p.get("width", 1)))
                    self.sp_msb.setValue(int(p.get("msb", 0)))
                    self.sp_lsb.setValue(int(p.get("lsb", 0)))
                    self.sp_show_name.setChecked(bool(p.get("show_name", True)))
                    self.sp_show_num.setChecked(bool(p.get("show_pin_number", False)))

            # Highlight active element in list
            for i in range(self.elements_list.count()):
                it = self.elements_list.item(i)
                kind, idx = it.data(Qt.ItemDataRole.UserRole)
                sel = (kind == "prim" and idx in self.scene.selected_prim_indices) or (
                    kind == "pin" and idx in self.scene.selected_pin_indices
                )
                it.setSelected(sel)
        finally:
            self._loading_ui = False

    def _on_element_clicked(self, item: QListWidgetItem) -> None:
        kind, idx = item.data(Qt.ItemDataRole.UserRole)
        if kind == "prim":
            self.scene.selected_prim_indices = {idx}
            self.scene.selected_pin_indices.clear()
        else:
            self.scene.selected_pin_indices = {idx}
            self.scene.selected_prim_indices.clear()
        self._refresh_selection_inspector()
        self.scene.update()

    def _on_pin_table_selected(self) -> None:
        row = self.pins_tbl.currentRow()
        if row >= 0:
            self.scene.selected_pin_indices = {row}
            self.scene.selected_prim_indices.clear()
            self.scene.update()

    def _commit_selected_prim(self) -> None:
        if self._loading_ui or len(self.scene.selected_prim_indices) != 1:
            return
        idx = next(iter(self.scene.selected_prim_indices))

        def _mut(d: dict[str, Any]) -> None:
            prims = d.get("primitives", [])
            if not (0 <= idx < len(prims)):
                return
            pr = prims[idx]
            for k, sp in self.prim_geom_fields.items():
                if sp.isVisible():
                    pr[k] = round(sp.value(), 2)
            if pr.get("type") == "text":
                pr["text"] = self.prim_text_edit.text()
                pr["font_size"] = self.prim_font_size.value()
            pr["stroke_width"] = self.prim_stroke_w.value()
            pr["stroke_style"] = self.prim_stroke_style.currentText()
            pr["color_role"] = self.prim_color_role.currentText()
            pr["fill"] = self.prim_fill.currentText()
        self._push_change(_mut, "Edit Shape Properties")

    def _commit_selected_pin(self) -> None:
        if self._loading_ui or len(self.scene.selected_pin_indices) != 1:
            return
        idx = next(iter(self.scene.selected_pin_indices))

        def _mut(d: dict[str, Any]) -> None:
            pins = d.get("pins", [])
            if not (0 <= idx < len(pins)):
                return
            p = pins[idx]
            pid = self.sp_id.text().strip()
            if pid:
                p["id"] = pid
            p["name"] = self.sp_name.text().strip() or p["id"]
            p["x"] = self.sp_x.value()
            p["y"] = self.sp_y.value()
            p["orientation"] = self.sp_orient.currentText()
            p["direction"] = self.sp_dir.currentText()
            p["domain"] = self.sp_dom.currentText()
            p["width"] = self.sp_width.value()
            p["msb"] = self.sp_msb.value()
            p["lsb"] = self.sp_lsb.value()
            p["show_name"] = self.sp_show_name.isChecked()
            p["show_pin_number"] = self.sp_show_num.isChecked()
        self._push_change(_mut, "Edit Pin Properties")

    def _update_mapping_status(self) -> None:
        ok, msg = _check_pin_mapping(self.sym)
        if ok:
            self.mapping_lbl.setStyleSheet("color: #80ed99; background: #102418; border: 1px solid #245c38; padding: 4px 8px; border-radius: 4px;")
        else:
            self.mapping_lbl.setStyleSheet("color: #ffd166; background: #261f0d; border: 1px solid #6b5219; padding: 4px 8px; border-radius: 4px;")
        self.mapping_lbl.setText(msg)

    def _on_backend_changed(self, backend: str) -> None:
        if self._loading_ui:
            return

        def _mut(d: dict[str, Any]) -> None:
            d["backend"] = backend
            b = d.get("binding", {})
            if b.get("kind") != backend:
                if backend in ("ngspice_primitive", "ngspice_model"):
                    d["binding"] = {
                        "kind": backend,
                        "card_template": "{REF} {PIN:1} {PIN:2} {VALUE} {PARAMS}" if backend == "ngspice_primitive" else "{REF} {PIN:1} {PIN:2} {MODEL}",
                    }
                    if backend == "ngspice_model":
                        d["binding"]["model_name"] = "CUSTOM_MOD"
                        d["binding"]["inline_model"] = ".model CUSTOM_MOD D(Is=1e-12 Rs=0.5)"
                elif backend == "ngspice_subckt":
                    d["binding"] = {
                        "kind": "ngspice_subckt",
                        "subckt_name": d.get("name", "SUBCKT").replace(" ", "_"),
                        "subckt_file": "",
                        "pin_order": [p.get("id", "") for p in d.get("pins", [])],
                        "default_params": {},
                    }
                elif backend == "verilator_dcosim":
                    d["binding"] = {
                        "kind": "verilator_dcosim",
                        "top_module": d.get("name", "block").replace(" ", "_").lower(),
                        "source_files": [],
                        "port_map": [
                            {"pin_id": p.get("id", ""), "port_name": p.get("id", ""), "msb": int(p.get("msb", 0)), "lsb": int(p.get("lsb", 0))}
                            for p in d.get("pins", [])
                        ],
                        "module_params": {},
                        "clk_hint_hz": 0.0,
                    }
        self._push_change(_mut, "Change Backend")

    def _commit_identity_from_ui(self) -> None:
        if self._loading_ui:
            return

        def _mut(d: dict[str, Any]) -> None:
            d["id"] = self.id_edit.text().strip() or d.get("id", "")
            d["name"] = self.name_edit.text().strip() or d.get("name", "")
            d["category"] = self.cat_edit.text().strip()
            d["ref_prefix"] = self.prefix_edit.text().strip() or "U"
            d["description"] = self.desc_edit.text().strip()
            d["tags"] = [t.strip() for t in self.tags_edit.text().split(",") if t.strip()]
            d["domain"] = self.domain_combo.currentText()
            d["allow_rotate"] = self.rot_chk.isChecked()
            d["allow_mirror"] = self.mir_chk.isChecked()
        self._push_change(_mut, "Edit Symbol Identity")

    def _commit_pins_from_table(self) -> None:
        if self._loading_ui:
            return
        old_pins = self.sym.get("pins", [])
        new_pins: list[dict[str, Any]] = []
        for r in range(self.pins_tbl.rowCount()):
            cell = lambda c, default="": (self.pins_tbl.item(r, c).text().strip() if self.pins_tbl.item(r, c) else default)  # noqa: E731
            try:
                px, py = int(float(cell(2, "0"))), int(float(cell(3, "0")))
                w = max(1, int(float(cell(7, "1"))))
                msb, lsb = int(float(cell(8, "0"))), int(float(cell(9, "0")))
            except ValueError:
                return
            pid = cell(0)
            if not pid:
                continue
            prev = old_pins[r] if r < len(old_pins) else {}
            new_pins.append(_pin_dict(
                pid, cell(1, pid), px, py,
                cell(4, "left") if cell(4) in ("left", "right", "top", "bottom") else "left",
                cell(5, "passive") if cell(5) in ("input", "output", "inout", "power", "passive") else "passive",
                cell(6, "analog") if cell(6) in ("analog", "digital") else "analog",
                width=w, msb=msb, lsb=lsb,
                show_name=bool(prev.get("show_name", True)),
                show_pin_number=bool(prev.get("show_pin_number", False)),
            ))
        self._push_change(lambda d: d.__setitem__("pins", new_pins), "Edit Pins")

    def _remove_selected_pin_row(self) -> None:
        row = self.pins_tbl.currentRow()
        if row < 0:
            return
        self._push_change(lambda d: d["pins"].pop(row) if row < len(d.get("pins", [])) else None, "Remove Pin")

    def _sync_pin_order_from_pins(self) -> None:
        order = [str(p.get("id", "")) for p in self.sym.get("pins", []) if p.get("id")]
        self.b_pin_order_edit.setText(", ".join(order))
        self._commit_binding_from_ui()

    def _sync_model_card_from_params_dict(self, d: dict[str, Any]) -> None:
        if d.get("backend") != "ngspice_model":
            return
        b = d.setdefault("binding", {})
        im = str(b.get("inline_model", ""))
        mname, mtype, kvs = parse_spice_model_card(im)
        mname = str(b.get("model_name") or mname or "CUSTOM_MOD")
        mtype = mtype or self.b_model_type_combo.currentText().strip() or "D"
        for pr in d.get("params", []):
            pn = str(pr.get("name", "")).strip()
            pv = str(pr.get("default", "")).strip()
            if pn and pv and pn.lower() not in ("value", "note"):
                existing_k = next((k for k in kvs if k.lower() == pn.lower()), pn)
                kvs[existing_k] = pv
        b["inline_model"] = format_spice_model_card(mname, mtype, kvs)

    def _sync_inline_model_to_params(self) -> None:
        text = self.b_inline_model_edit.toPlainText().strip()
        mname, mtype, kvs = parse_spice_model_card(text)
        if not mtype:
            QMessageBox.information(self, "Invalid .model Card", "Enter a valid line like: .model MYMOD D(Is=1e-12 Rs=0.5)")
            return

        def _mut(d: dict[str, Any]) -> None:
            b = d.setdefault("binding", {})
            b["model_name"] = mname
            b["inline_model"] = text
            params = d.setdefault("params", [])
            by_low = {str(p.get("name", "")).lower(): p for p in params}
            for k, v in kvs.items():
                if k.lower() in by_low:
                    by_low[k.lower()]["default"] = v
                else:
                    params.append({"name": k, "type": "string", "default": v, "unit": "", "description": f"{mtype} model parameter", "show_on_schematic": False})
        self._push_change(_mut, "Sync .model Parameters")

    def _on_inline_model_edited(self) -> None:
        if self._loading_ui:
            return
        self.sym.setdefault("binding", {})["inline_model"] = self.b_inline_model_edit.toPlainText().strip()
        self.netlist_preview.setPlainText(generate_netlist_preview(self.sym))

    def _on_inline_subckt_edited(self) -> None:
        if self._loading_ui:
            return
        self.sym.setdefault("binding", {})["inline_subckt"] = self.b_inline_subckt_edit.toPlainText()
        self.netlist_preview.setPlainText(generate_netlist_preview(self.sym))

    def _on_inline_verilog_edited(self) -> None:
        if self._loading_ui:
            return
        self.sym.setdefault("binding", {})["inline_source"] = self.b_inline_v_edit.toPlainText()
        self.netlist_preview.setPlainText(generate_netlist_preview(self.sym))

    def _apply_bridge_preset(self) -> None:
        if self._loading_ui:
            return
        key = str(self.b_bridge_preset.currentData() or "")

        def _mut(d: dict[str, Any]) -> None:
            b = d.setdefault("binding", {})
            if key and key in BRIDGE_PRESETS:
                b["bridge"] = dict(BRIDGE_PRESETS[key])
            else:
                b.pop("bridge", None)
        self._push_change(_mut, "Set Bridge Preset")

    def _commit_binding_from_ui(self) -> None:
        if self._loading_ui:
            return
        backend = self.backend_combo.currentText()

        def _mut(d: dict[str, Any]) -> None:
            old_b = d.get("binding", {})
            b: dict[str, Any] = {"kind": backend}
            if backend in ("ngspice_primitive", "ngspice_model"):
                b["card_template"] = self.b_card_edit.text().strip()
                mname = self.b_model_name_edit.text().strip()
                if mname:
                    b["model_name"] = mname
                mf = self.b_model_file_edit.text().strip()
                if mf:
                    b["model_file"] = mf
                im = self.b_inline_model_edit.toPlainText().strip()
                if im:
                    b["inline_model"] = im
            elif backend == "ngspice_subckt":
                b["subckt_name"] = self.b_subckt_name_edit.text().strip()
                sf = self.b_subckt_file_edit.text().strip()
                if sf:
                    b["subckt_file"] = sf
                inl = self.b_inline_subckt_edit.toPlainText().strip()
                if inl:
                    b["inline_subckt"] = inl
                b["pin_order"] = [x.strip() for x in self.b_pin_order_edit.text().split(",") if x.strip()]
                b["default_params"] = dict(old_b.get("default_params", {}))
            elif backend == "verilator_dcosim":
                b["top_module"] = self.b_top_mod_edit.text().strip()
                files = [x.strip() for x in self.b_v_files_edit.text().split(",") if x.strip()]
                if files:
                    b["source_files"] = files
                inl = self.b_inline_v_edit.toPlainText().strip()
                if inl:
                    b["inline_source"] = inl
                try:
                    clk_val = float(self.b_clk_hz_edit.text().strip() or "0")
                except ValueError:
                    clk_val = 0.0
                b["clk_hint_hz"] = max(0.0, clk_val)
                pmap: list[dict[str, Any]] = []
                for r in range(self.port_map_tbl.rowCount()):
                    cell = lambda c, dval="": (self.port_map_tbl.item(r, c).text().strip() if self.port_map_tbl.item(r, c) else dval)  # noqa: E731
                    pid, pname = cell(0), cell(1)
                    if not pid or not pname:
                        continue
                    try:
                        msb, lsb = int(float(cell(2, "0"))), int(float(cell(3, "0")))
                    except ValueError:
                        msb, lsb = 0, 0
                    pmap.append({"pin_id": pid, "port_name": pname, "msb": msb, "lsb": lsb})
                b["port_map"] = pmap
                b["module_params"] = dict(old_b.get("module_params", {}))
                if old_b.get("bridge"):
                    b["bridge"] = dict(old_b["bridge"])
            d["binding"] = b
        self._push_change(_mut, "Edit Simulation Binding")

    def _add_port_map_row(self) -> None:
        self._loading_ui = True
        r = self.port_map_tbl.rowCount()
        self.port_map_tbl.insertRow(r)
        for c, v in enumerate(("pin", "port", "0", "0")):
            self.port_map_tbl.setItem(r, c, QTableWidgetItem(v))
        self._loading_ui = False
        self._commit_binding_from_ui()

    def _remove_port_map_row(self) -> None:
        row = self.port_map_tbl.currentRow()
        if row >= 0:
            self.port_map_tbl.removeRow(row)
            self._commit_binding_from_ui()

    def _add_param_row(self) -> None:
        self._loading_ui = True
        r = self.params_tbl.rowCount()
        self.params_tbl.insertRow(r)
        for c, v in enumerate((f"p{r + 1}", "string", "", "", "true", "")):
            self.params_tbl.setItem(r, c, QTableWidgetItem(v))
        self._loading_ui = False
        self._commit_params_from_table()

    def _remove_param_row(self) -> None:
        row = self.params_tbl.currentRow()
        if row >= 0:
            self.params_tbl.removeRow(row)
            self._commit_params_from_table()

    def _commit_params_from_table(self) -> None:
        if self._loading_ui:
            return
        params: list[dict[str, Any]] = []
        for r in range(self.params_tbl.rowCount()):
            cell = lambda c, dv="": (self.params_tbl.item(r, c).text().strip() if self.params_tbl.item(r, c) else dv)  # noqa: E731
            name = cell(0)
            if not name:
                continue
            ptype = cell(1, "string")
            if ptype not in ("string", "float", "int", "bool", "enum"):
                ptype = "string"
            params.append({
                "name": name,
                "type": ptype,
                "default": cell(2, ""),
                "unit": cell(3, ""),
                "show_on_schematic": cell(4, "true").lower() not in ("0", "false", "no"),
                "description": cell(5, ""),
            })

        def _mut(d: dict[str, Any]) -> None:
            d["params"] = params
            self._sync_model_card_from_params_dict(d)
        self._push_change(_mut, "Edit Parameters")

    # ---- Model File Browsing & C++ Auto-Detect ----

    def _browse_model_file(self, kind: str, target_edit: QLineEdit) -> None:
        exts = " ".join(f"*{e}" for e in (SPICE_EXTS if kind == "spice" else VERILOG_EXTS))
        start = str(self.workspace.spice_models_dir if (self.workspace and kind == "spice") else "")
        fp, _ = QFileDialog.getOpenFileName(self, f"Select {kind.upper()} Model File", start, f"Models ({exts});;All Files (*)")
        if not fp:
            return
        src = Path(fp)
        if self.workspace is not None:
            if not self.workspace.is_path_confined(src):
                try:
                    src = self.workspace.import_model_file(src, kind)
                except FileExistsError:
                    dst_dir = self.workspace.spice_models_dir if kind == "spice" else self.workspace.verilog_models_dir
                    src = dst_dir / src.name
            target_edit.setText(src.resolve().relative_to(self.workspace.root.resolve()).as_posix())
        else:
            target_edit.setText(src.as_posix())
        self._commit_binding_from_ui()

    def _browse_verilog_source(self) -> None:
        exts = " ".join(f"*{e}" for e in VERILOG_EXTS)
        start = str(self.workspace.verilog_models_dir if self.workspace else "")
        fp, _ = QFileDialog.getOpenFileName(self, "Select Verilog Source", start, f"Verilog ({exts});;All Files (*)")
        if not fp:
            return
        src = Path(fp)
        if self.workspace is not None:
            if not self.workspace.is_path_confined(src):
                try:
                    src = self.workspace.import_model_file(src, "verilog")
                except FileExistsError:
                    src = self.workspace.verilog_models_dir / src.name
            rel = src.resolve().relative_to(self.workspace.root.resolve()).as_posix()
        else:
            rel = src.as_posix()
        self.b_v_files_edit.setText(rel)
        self._commit_binding_from_ui()

    def auto_detect_subckt_ports(self) -> bool:
        file_arg = self.b_subckt_file_edit.text().strip()
        if not file_arg:
            QMessageBox.information(self, "Select File", "Choose a SPICE .lib/.sub file first.")
            return False
        env = run_mixsim_tool(
            "model.inspect_spice_subckt",
            {"file": file_arg},
            workspace_dir=self.workspace.root if self.workspace else None,
        )
        if not env.get("ok"):
            self._show_diagnostics(env)
            return False
        subckts = env.get("data", {}).get("subckts", [])
        if not subckts:
            QMessageBox.warning(self, "No .subckt Found", f"No .subckt header found in {file_arg}.")
            return False
        sc = subckts[0]
        sc_name = str(sc.get("name", ""))
        ports = [str(p) for p in sc.get("ports", [])]
        sc_params = sc.get("default_params", {}) if isinstance(sc.get("default_params"), dict) else {}

        def _mut(d: dict[str, Any]) -> None:
            b = d.setdefault("binding", {})
            b["kind"] = "ngspice_subckt"
            b["subckt_name"] = sc_name
            b["subckt_file"] = file_arg
            b.pop("inline_subckt", None)
            b["pin_order"] = ports
            if sc_params:
                b["default_params"] = {str(k): str(v) for k, v in sc_params.items()}
                existing = {str(p.get("name", "")).lower() for p in d.get("params", [])}
                for k, v in sc_params.items():
                    if str(k).lower() not in existing:
                        d.setdefault("params", []).append({
                            "name": str(k), "type": "string", "default": str(v),
                            "unit": "", "description": "Subcircuit parameter", "show_on_schematic": False,
                        })
            existing_pins = {p["id"]: p for p in d.get("pins", [])}
            if set(ports) != set(existing_pins):
                left_n = (len(ports) + 1) // 2
                pins = []
                for i, pid in enumerate(ports):
                    if i < left_n:
                        y = -((left_n - 1) * 10) + i * 20
                        pins.append(_pin_dict(pid, pid, -40, y, "left", "passive", "analog"))
                    else:
                        ri = i - left_n
                        rn = len(ports) - left_n
                        y = -((rn - 1) * 10) + ri * 20
                        pins.append(_pin_dict(pid, pid, 40, y, "right", "passive", "analog"))
                d["pins"] = pins
        self._push_change(_mut, f"Import .subckt {sc_name} ports")
        self.statusBar().showMessage(f"Detected .subckt {sc_name} ({len(ports)} ports)")
        return True

    def auto_detect_verilog_ports(self) -> bool:
        files = [x.strip() for x in self.b_v_files_edit.text().split(",") if x.strip()]
        if not files:
            QMessageBox.information(self, "Select File", "Choose a Verilog/SV source file first.")
            return False
        args: dict[str, Any] = {"files": files}
        hint = self.b_top_mod_edit.text().strip()
        if hint:
            args["top_module"] = hint
        env = run_mixsim_tool(
            "model.inspect_verilog_ports",
            args,
            workspace_dir=self.workspace.root if self.workspace else None,
        )
        if not env.get("ok") and hint:
            env = run_mixsim_tool(
                "model.inspect_verilog_ports",
                {"files": files},
                workspace_dir=self.workspace.root if self.workspace else None,
            )
        if not env.get("ok"):
            self._show_diagnostics(env)
            return False
        data = env.get("data", {})
        top = str(data.get("top_module") or data.get("module_name") or "")
        ports = data.get("ports", [])
        if not ports:
            QMessageBox.warning(self, "No Ports Found", "Verilator returned no primary I/O ports.")
            return False

        def _mut(d: dict[str, Any]) -> None:
            ins = [p for p in ports if str(p.get("direction", "input")).lower() == "input"]
            outs = [p for p in ports if str(p.get("direction", "input")).lower() != "input"]
            pins = []
            pmap = []
            for side_list, x, orient in ((ins, -40, "left"), (outs, 40, "right")):
                n = len(side_list)
                for i, pinfo in enumerate(side_list):
                    pname = str(pinfo.get("name", f"p{i}"))
                    direction = str(pinfo.get("direction", "input")).lower()
                    if direction not in ("input", "output", "inout"):
                        direction = "input"
                    msb = int(pinfo.get("msb", 0))
                    lsb = int(pinfo.get("lsb", 0))
                    width = int(pinfo.get("width", abs(msb - lsb) + 1))
                    disp = f"{pname}[{msb}:{lsb}]" if width > 1 else pname
                    y = -((n - 1) * 10) + i * 20
                    pins.append(_pin_dict(pname, disp, x, y, orient, direction, "digital", width=width, msb=msb, lsb=lsb))
                    pmap.append({"pin_id": pname, "port_name": pname, "msb": msb, "lsb": lsb})
            d["domain"] = "digital"
            d["backend"] = "verilator_dcosim"
            d["pins"] = pins
            mod_params = {
                str(pr["name"]): str(pr.get("default", ""))
                for pr in data.get("params", [])
                if isinstance(pr, dict) and pr.get("name")
            }
            d["binding"] = {
                "kind": "verilator_dcosim",
                "top_module": top or d.get("binding", {}).get("top_module", "top"),
                "source_files": files,
                "port_map": pmap,
                "module_params": mod_params,
                "clk_hint_hz": float(d.get("binding", {}).get("clk_hint_hz", 0.0)),
            }
            # Surface detected Verilog module parameters in Parameters tab.
            existing = {str(p.get("name", "")).lower() for p in d.get("params", [])}
            for k, v in mod_params.items():
                if k.lower() not in existing:
                    d.setdefault("params", []).append({
                        "name": k, "type": "string", "default": v,
                        "unit": "", "description": "Verilog module parameter", "show_on_schematic": False,
                    })
            rows = max(len(ins), len(outs), 2)
            half_h = max(30, rows * 10 + 10)
            prims = [pr for pr in d.get("primitives", []) if pr.get("type") not in ("rect", "line")]
            new_prims = [{
                "type": "rect", "x": -30, "y": -half_h, "w": 60, "h": half_h * 2,
                "stroke_width": 2.0, "stroke_style": "solid", "color_role": "body", "fill": "body",
            }]
            for pin in pins:
                new_prims.append(_line_prim(pin["x"], pin["y"], -30 if pin["x"] < 0 else 30, pin["y"], width=2.0 if pin["width"] > 1 else 1.5))
            new_prims.extend(prims)
            d["primitives"] = new_prims
        self._push_change(_mut, f"Auto-detect Verilog ports ({top})")
        self.statusBar().showMessage(f"Detected {len(ports)} port(s) from module '{top}'")
        return True

    # ---- Validate & Save (real C++ backend) ----

    def _clean_symbol_dict(self) -> dict[str, Any]:
        out = {k: v for k, v in copy.deepcopy(self.sym).items() if not str(k).startswith("_")}
        out["schema_version"] = 1
        recompute_symbol_bbox(out)
        return out

    def _show_diagnostics(self, env: dict[str, Any]) -> None:
        self.diag_list.clear()
        for err in env.get("errors") or []:
            msg = f"[ERROR] [{err.get('code', 'ERROR')}] {err.get('message', '')}"
            if err.get("suggestion"):
                msg += f" — {err['suggestion']}"
            it = QListWidgetItem(msg)
            it.setForeground(QColor("#ff4d6d"))
            self.diag_list.addItem(it)
        for warn in env.get("warnings") or []:
            it = QListWidgetItem(f"[WARN] [{warn.get('code', 'WARN')}] {warn.get('message', '')}")
            it.setForeground(QColor("#ffd166"))
            self.diag_list.addItem(it)
        if env.get("ok") and not (env.get("warnings") or []):
            it = QListWidgetItem("[OK] Symbol definition is valid.")
            it.setForeground(QColor("#80ed99"))
            self.diag_list.addItem(it)

    def validate_symbol(self) -> dict[str, Any]:
        sym_clean = self._clean_symbol_dict()
        env = run_mixsim_tool(
            "symbol.validate",
            {"symbol": sym_clean},
            workspace_dir=self.workspace.root if self.workspace else None,
        )
        self._show_diagnostics(env)
        self.statusBar().showMessage("Validation passed" if env.get("ok") else "Validation failed — see diagnostics")
        return env

    def save_symbol(self) -> bool:
        sym_clean = self._clean_symbol_dict()
        if self.workspace is not None:
            cmd = "symbol.update" if (self.symbol_path and self.symbol_path.exists()) else "symbol.create"
            env = run_mixsim_tool(
                cmd,
                {"symbol": sym_clean, "overwrite": True},
                workspace_dir=self.workspace.root,
            )
            self._show_diagnostics(env)
            if not env.get("ok"):
                self.statusBar().showMessage("Save blocked — fix validation errors")
                return False
            rel = env.get("data", {}).get("path", "")
            safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(sym_clean["id"])).strip("_") or "symbol"
            saved_path = (self.workspace.root / rel).resolve() if rel else self.workspace.symbols_dir / f"{safe_id}.symbol.json"
            self.symbol_path = saved_path
            self.sym = sym_clean
            self.undo_stack.setClean()
            self._update_title()
            self.statusBar().showMessage(f"Saved symbol {sym_clean['id']} -> {rel}")
            self.symbol_saved.emit(saved_path, str(sym_clean["id"]))
            return True

        env = self.validate_symbol()
        if not env.get("ok"):
            return False
        if self.symbol_path is None:
            safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(sym_clean["id"])).strip("_") or "symbol"
            fp, _ = QFileDialog.getSaveFileName(self, "Save Symbol", f"{safe_id}.symbol.json", "MixSim Symbol (*.symbol.json)")
            if not fp:
                return False
            self.symbol_path = Path(fp).resolve()
        self.symbol_path.write_text(json.dumps(sym_clean, indent=2) + "\n", encoding="utf-8")
        self.sym = sym_clean
        self.undo_stack.setClean()
        self._update_title()
        self.symbol_saved.emit(self.symbol_path, str(sym_clean["id"]))
        return True
