"""Live IPC bridge synchronizing remote AI tool edits with an open MixSim GUI.

Uses workspace-local files under `<workspace>/.mixsim_ipc/`:
  - `state.json`: live snapshot written by the attached WorkspaceWindow
  - `queue.jsonl`: newline-delimited commands appended by `mixsim-cli tool` / MCP
  - `acks.jsonl`: per-command execution receipts

All remote schematic mutations are applied via the tab's existing `QUndoStack`
commands so the user can Undo/Redo AI edits cleanly.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Optional

from PyQt6.QtCore import QObject, QTimer
from PyQt6 import sip

from workspace import atomic_write_text


def _point_tuple(obj: dict[str, Any], default: tuple[int, int] = (0, 0)) -> tuple[int, int]:
    return (int(obj.get("x", default[0])), int(obj.get("y", default[1])))


def _manhattan_segments(
    p1: tuple[int, int], p2: tuple[int, int], style: str = "hv"
) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    if p1 == p2:
        return []
    if p1[0] == p2[0] or p1[1] == p2[1]:
        return [(p1, p2)]
    corner = (p1[0], p2[1]) if style.lower() == "vh" else (p2[0], p1[1])
    return [(p1, corner), (corner, p2)]


class GuiSyncBridge(QObject):
    """Polls `<workspace>/.mixsim_ipc/queue.jsonl` and drives live GUI updates."""

    def __init__(self, workspace_window: Any, poll_interval_ms: int = 250) -> None:
        super().__init__(workspace_window)
        self.ws_win = workspace_window
        self.ws = workspace_window.workspace
        self.ipc_dir = self.ws.root / ".mixsim_ipc"
        self.state_path = self.ipc_dir / "state.json"
        self.queue_path = self.ipc_dir / "queue.jsonl"
        self.acks_path = self.ipc_dir / "acks.jsonl"
        self._offset = 0
        self._highlighted_components: list[str] = []
        self._highlighted_nets: list[str] = []
        self._timer = QTimer(self)
        self._timer.setInterval(poll_interval_ms)
        self._timer.timeout.connect(self.poll_once)

        self.ipc_dir.mkdir(parents=True, exist_ok=True)
        # Start polling from the current end of queue so stale commands don't replay on restart.
        if self.queue_path.exists():
            self._offset = self.queue_path.stat().st_size
        self.write_state()

    def start(self) -> None:
        if not self._timer.isActive():
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        try:
            self.state_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _resolve_path(self, raw: str) -> Path:
        p = Path(raw)
        if not p.is_absolute():
            p = self.ws.root / p
        resolved = p.resolve()
        if not self.ws._is_inside(resolved):
            raise ValueError(f"PATH_TRAVERSAL: Path escapes active workspace: {raw}")
        return resolved

    def _find_schematic_window(self, path: Optional[str] = None) -> Any:
        wins = getattr(self.ws_win, "_schematic_wins", {})
        if path:
            target = self._resolve_path(path)
            for p, win in list(wins.items()):
                if sip.isdeleted(win):
                    continue
                if p.resolve() == target:
                    return win
                for tab in getattr(win, "_tabs", []):
                    if tab.path is not None and tab.path.resolve() == target:
                        return win
            return None
        for win in list(wins.values()):
            if not sip.isdeleted(win):
                return win
        return None

    def _find_tab(self, path: Optional[str] = None) -> tuple[Any, Any]:
        win = self._find_schematic_window(path)
        if win is None:
            return None, None
        if path:
            target = self._resolve_path(path)
            for i, tab in enumerate(getattr(win, "_tabs", [])):
                if tab.path is not None and tab.path.resolve() == target:
                    win.sch_tabs.setCurrentIndex(i)
                    return win, tab
            return None, None
        return win, win._active_tab()

    def _active_waveform_window(self) -> Any:
        for win in reversed(getattr(self.ws_win, "_wf_wins", [])):
            if not sip.isdeleted(win) and hasattr(win, "plot_signals"):
                return win
        return None

    def snapshot_state(self) -> dict[str, Any]:
        open_sch: list[str] = []
        active_sch = ""
        for win in list(getattr(self.ws_win, "_schematic_wins", {}).values()):
            if sip.isdeleted(win):
                continue
            for tab in getattr(win, "_tabs", []):
                if tab.path is not None:
                    open_sch.append(str(tab.path.resolve()))
            cur = win._active_tab()
            if cur is not None and cur.path is not None:
                active_sch = str(cur.path.resolve())
        wf_win = self._active_waveform_window()
        wf_state: dict[str, Any] = {}
        if wf_win is not None:
            wf_state = {
                "file": str(wf_win._current_file) if getattr(wf_win, "_current_file", None) else "",
                "x_min": float(wf_win.canvas.x_min),
                "x_max": float(wf_win.canvas.x_max),
                "visible_signals": [e.name for e in getattr(wf_win, "entries", []) if e.visible],
            }
        return {
            "attached": True,
            "workspace": str(self.ws.root.resolve()),
            "open_schematics": open_sch,
            "active_schematic": active_sch,
            "highlighted_components": list(self._highlighted_components),
            "highlighted_nets": list(self._highlighted_nets),
            "waveform": wf_state,
        }

    def write_state(self) -> None:
        try:
            atomic_write_text(self.state_path, json.dumps(self.snapshot_state(), indent=2) + "\n")
        except OSError:
            pass

    def _append_ack(self, ack: dict[str, Any]) -> None:
        try:
            self.ipc_dir.mkdir(parents=True, exist_ok=True)
            with self.acks_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(ack) + "\n")
        except OSError:
            pass

    def poll_once(self) -> int:
        """Process any newly appended complete JSONL commands in queue.jsonl."""
        try:
            size = self.queue_path.stat().st_size
        except OSError:
            return 0
        if size < self._offset:
            self._offset = 0
        if size == self._offset:
            return 0
        processed = 0
        try:
            with self.queue_path.open("rb") as f:
                f.seek(self._offset)
                chunk = f.read()
        except OSError:
            return 0
        # Only consume up to the last newline so concurrent writers cannot split a JSON line.
        last_nl = chunk.rfind(b"\n")
        if last_nl < 0:
            return 0
        complete = chunk[: last_nl + 1]
        self._offset += len(complete)
        for raw_line in complete.decode("utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                cmd = json.loads(line)
                res = self.apply_remote_command(cmd)
                self._append_ack({"ok": True, "cmd": cmd.get("cmd", ""), "result": res})
                processed += 1
            except Exception as exc:
                self._append_ack({"ok": False, "error": str(exc)})
        self.write_state()
        return processed

    def _apply_schematic_op_undoable(self, tab: Any, op: str, args: dict[str, Any]) -> dict[str, Any]:
        from schematic_editor import (
            AddComponentCommand,
            AddWiresCommand,
            ComponentDef,
            DeleteItemsCommand,
            EditComponentCommand,
            EditWireLabelCommand,
            MoveComponentsCommand,
            WireDef,
        )

        doc = tab.doc
        scene = tab.scene
        stack = tab.undo_stack
        name = op.split(".", 1)[-1]

        if name == "place_instance":
            sym_id = args["symbol_id"]
            cid = args.get("id") or doc.next_comp_id(sym_id)
            if any(c.id == cid for c in doc.components):
                raise ValueError(f"Component already exists: {cid}")
            comp = ComponentDef(
                id=cid,
                symbol_id=sym_id,
                value=str(args.get("value", "")),
                position=_point_tuple(args.get("position", {})),
                rotation_deg=int(args.get("rotation_deg", 0)),
                mirrored=bool(args.get("mirrored", False)),
                model_name=str(args.get("model_name", "")),
                model_card=str(args.get("model_card", "")),
                verilog_path=str(args.get("verilog_path", "")),
                params={str(k): str(v) for k, v in args.get("params", {}).items()},
            )
            stack.push(AddComponentCommand(doc, comp, scene.rebuild))
            return {"op": name, "id": cid}

        if name == "move_instance":
            cid = args["id"]
            comp = next((c for c in doc.components if c.id == cid), None)
            if comp is None:
                raise ValueError(f"Component not found: {cid}")
            new_pos = _point_tuple(args.get("position", {}), comp.position)
            stack.push(MoveComponentsCommand(doc, [(cid, comp.position, new_pos)], scene.rebuild))
            return {"op": name, "id": cid, "position": list(new_pos)}

        if name == "delete_instance":
            cid = args["id"]
            stack.push(DeleteItemsCommand(doc, {cid}, set(), scene.rebuild))
            return {"op": name, "id": cid}

        if name == "update_properties":
            cid = args["id"]
            comp = next((c for c in doc.components if c.id == cid), None)
            if comp is None:
                raise ValueError(f"Component not found: {cid}")
            updated = copy.deepcopy(comp)
            for key in ("value", "model_name", "model_card", "verilog_path"):
                if key in args:
                    setattr(updated, key, str(args[key]))
            if "position" in args and isinstance(args["position"], dict):
                updated.position = _point_tuple(args["position"], updated.position)
            if "rotation_deg" in args:
                updated.rotation_deg = int(args["rotation_deg"])
            if "mirrored" in args:
                updated.mirrored = bool(args["mirrored"])
            if "params" in args and isinstance(args["params"], dict):
                if args.get("replace_params"):
                    updated.params = {}
                for k, v in args["params"].items():
                    if v is None:
                        updated.params.pop(str(k), None)
                    else:
                        updated.params[str(k)] = str(v)
            stack.push(EditComponentCommand(doc, cid, updated, scene.rebuild))
            return {"op": name, "id": cid}

        def _alloc_wire_id(used: set[str]) -> str:
            idx = 1
            while f"w{idx}" in used:
                idx += 1
            wid = f"w{idx}"
            used.add(wid)
            return wid

        if name == "add_wire":
            s = _point_tuple(args["start"])
            e = _point_tuple(args["end"])
            label = str(args.get("label", ""))
            segs = _manhattan_segments(s, e, str(args.get("route_style", "hv"))) if args.get("orthogonal") else [(s, e)]
            used_ids = {w.id for w in doc.wires}
            wires: list[WireDef] = []
            for idx, (pa, pb) in enumerate(segs):
                if pa == pb:
                    continue
                if len(segs) == 1 and args.get("id"):
                    wid = str(args["id"])
                    used_ids.add(wid)
                else:
                    wid = _alloc_wire_id(used_ids)
                wires.append(WireDef(id=wid, start=pa, end=pb, label=label if idx == 0 else ""))
            if wires:
                stack.push(AddWiresCommand(doc, wires, scene.rebuild))
            return {"op": name, "wire_ids": [w.id for w in wires]}

        if name == "connect_pins":
            c1 = next((c for c in doc.components if c.id == args["from_id"]), None)
            c2 = next((c for c in doc.components if c.id == args["to_id"]), None)
            if c1 is None or c2 is None:
                raise ValueError("connect_pins: component not found")

            def _pin_pos(comp: Any, pin_ref: str) -> tuple[int, int]:
                low = pin_ref.lower()
                for p in doc.effective_pins(comp):
                    if p.id == pin_ref or p.id.lower() == low or p.name.lower() == low:
                        return comp.pin_world_pos(p)
                raise ValueError(f"Pin '{pin_ref}' not found on {comp.id}")

            p1 = _pin_pos(c1, str(args["from_pin"]))
            p2 = _pin_pos(c2, str(args["to_pin"]))
            label = str(args.get("label", ""))
            segs = _manhattan_segments(p1, p2, str(args.get("route_style", "hv")))
            used_ids = {w.id for w in doc.wires}
            wires = []
            for idx, (pa, pb) in enumerate(segs):
                wid = _alloc_wire_id(used_ids)
                wires.append(WireDef(id=wid, start=pa, end=pb, label=label if idx == 0 else ""))
            if wires:
                stack.push(AddWiresCommand(doc, wires, scene.rebuild))
            return {"op": name, "wire_ids": [w.id for w in wires]}

        if name == "delete_wire":
            wid = args["id"]
            stack.push(DeleteItemsCommand(doc, set(), {wid}, scene.rebuild))
            return {"op": name, "id": wid}

        if name == "label_net":
            label = str(args.get("label", ""))
            wid = args.get("wire_id")
            if wid:
                stack.push(EditWireLabelCommand(doc, str(wid), label, scene.rebuild))
                return {"op": name, "wire_id": wid, "label": label}
            raise ValueError("label_net requires wire_id")

        return {"op": name, "skipped": True}

    def apply_remote_command(self, cmd: dict[str, Any]) -> dict[str, Any]:
        kind = str(cmd.get("cmd", ""))

        if kind == "workspace.refresh":
            self.ws_win.refresh()
            return {"refreshed": True}

        if kind == "workspace.refresh_symbols":
            self.ws_win._notify_symbols_changed()
            return {"refreshed_symbols": True}

        if kind == "schematic.sync":
            path = cmd.get("path")
            win, tab = self._find_tab(path)
            if tab is None:
                return {"applied": False, "reason": "schematic_not_open"}
            res = self._apply_schematic_op_undoable(tab, str(cmd.get("op", "")), dict(cmd.get("args") or {}))
            if hasattr(win, "_refresh_inspector"):
                win._refresh_inspector()
            return {"applied": True, **res}

        if kind == "schematic.apply_batch":
            path = cmd.get("path")
            win, tab = self._find_tab(path)
            if tab is None:
                return {"applied": False, "reason": "schematic_not_open"}
            ops = list(cmd.get("ops") or [])
            results = []
            before_idx = tab.undo_stack.index()
            tab.undo_stack.beginMacro("AI Batch Edit")
            failed = False
            try:
                for item in ops:
                    results.append(self._apply_schematic_op_undoable(tab, str(item.get("op", "")), dict(item)))
            except Exception:
                failed = True
                raise
            finally:
                tab.undo_stack.endMacro()
                if failed and tab.undo_stack.index() > before_idx:
                    tab.undo_stack.undo()
            if hasattr(win, "_refresh_inspector"):
                win._refresh_inspector()
            return {"applied": True, "count": len(results), "results": results}

        if kind == "ui.open_view":
            view = str(cmd.get("view", "workspace")).lower()
            raw_path = cmd.get("path")
            if view == "workspace":
                self.ws_win.show()
                self.ws_win.raise_()
                return {"opened": "workspace"}
            if not raw_path:
                if view == "symbol":
                    self.ws_win.new_symbol()
                    return {"opened": "symbol"}
                raise ValueError(f"ui.open_view '{view}' requires 'path'")
            p = self._resolve_path(str(raw_path))
            if view == "schematic":
                self.ws_win.open_schematic(p)
            elif view == "symbol":
                self.ws_win.open_symbol(p)
            elif view == "verilog":
                self.ws_win.open_verilog(p)
            elif view == "waveform":
                self.ws_win.open_waveform(p)
            else:
                self.ws_win.open_item(p)
            return {"opened": view, "path": str(p)}

        if kind == "ui.highlight_items":
            if cmd.get("clear"):
                self._highlighted_components = []
                self._highlighted_nets = []
            else:
                if "components" in cmd:
                    self._highlighted_components = [str(c) for c in cmd.get("components") or []]
                if "nets" in cmd:
                    self._highlighted_nets = [str(n) for n in cmd.get("nets") or []]
            _win, tab = self._find_tab(cmd.get("path"))
            if tab is not None:
                tab.scene.set_error_components(set(self._highlighted_components))
            return {
                "components": list(self._highlighted_components),
                "nets": list(self._highlighted_nets),
            }

        if kind == "ui.plot_signals":
            raw_file = cmd.get("file")
            wf_win = None
            if raw_file:
                p = self._resolve_path(str(raw_file))
                wf_win = self.ws_win.open_waveform(p)
            else:
                wf_win = self._active_waveform_window()
            if wf_win is None:
                raise ValueError("No waveform window open and no 'file' provided.")
            signals = [str(s) for s in (cmd.get("signals") or [])]
            if signals:
                wf_win.plot_signals(signals, replace=bool(cmd.get("replace", False)))
            return {"plotted": signals}

        if kind == "ui.zoom_time_range":
            wf_win = self._active_waveform_window()
            if wf_win is None:
                raise ValueError("No waveform window open.")
            wf_win.zoom_time_range(
                cmd.get("t_start"),
                cmd.get("t_end"),
                fit_all=bool(cmd.get("fit_all", False)),
            )
            return {"x_min": float(wf_win.canvas.x_min), "x_max": float(wf_win.canvas.x_max)}

        return {"ignored": kind}
