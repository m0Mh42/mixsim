#!/usr/bin/env python3
"""Regression tests for v0.2.0 stability, GUI sync, Symbol Editor, MCP, and CLI fixes."""

from __future__ import annotations

import gc
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "gui"))
sys.path.insert(0, str(ROOT / "tools"))

from PyQt6.QtCore import QPoint, QPointF
from PyQt6.QtWidgets import QApplication

import app as mixsim_app
import gui_sync
import mixsim_mcp_server as mcp
import schematic_editor as se
import symbol_editor as symed
import waveform_viewer as wv
from workspace import Workspace, cli_env, create_workspace, find_cli_exe


def _qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_workspace_new_symbol_retained_and_compound_rename() -> None:
    app = _qapp()
    with tempfile.TemporaryDirectory() as td:
        ws = create_workspace(Path(td), "test_ws", se.starter_doc_for_template("blank").to_json_string())
        ws_win = mixsim_app.WorkspaceWindow(ws)

        # 1. WorkspaceWindow.new_symbol() must retain reference (not GC'd immediately)
        ws_win.new_symbol()
        gc.collect()
        app.processEvents()
        live_wins = [w for w in ws_win._symbol_wins.values() if w.isVisible()]
        assert len(live_wins) == 1, "New Symbol window from WorkspaceWindow was garbage-collected"
        for w in list(ws_win._symbol_wins.values()):
            w.close()

        # 2. Compound extensions (.symbol.json / .gtkw.json) must survive rename_file()
        sym_file = ws.symbols_dir / "old_part.symbol.json"
        sym_file.write_text('{"id":"ws:ic:old"}\n', encoding="utf-8")
        renamed_sym = ws.rename_file(sym_file, "new_part")
        assert renamed_sym.name == "new_part.symbol.json", f"Got {renamed_sym.name}"
        assert renamed_sym in ws.list_symbols()

        sess_file = ws.runs_path / "run1.gtkw.json"
        sess_file.write_text("{}\n", encoding="utf-8")
        renamed_sess = ws.rename_file(sess_file, "run2")
        assert renamed_sess.name == "run2.gtkw.json", f"Got {renamed_sess.name}"
        assert renamed_sess in ws.list_runs()

        ws_win.close()
        app.processEvents()
    print("OK: WorkspaceWindow new_symbol retention & compound-extension rename")


def test_symbol_editor_undo_prunes_stale_selection() -> None:
    app = _qapp()
    with tempfile.TemporaryDirectory() as td:
        ws = create_workspace(Path(td), "sym_undo_ws", se.starter_doc_for_template("blank").to_json_string())
        win = symed.SymbolEditorWindow(workspace=ws)
        before_n = len(win.sym["primitives"])
        # Push a new primitive and select its index (simulating drawing a shape)
        win._push_change(
            lambda d: d["primitives"].append(
                {"type": "rect", "x": -10, "y": -10, "w": 20, "h": 20, "stroke_width": 2.0}
            ),
            "Add Shape",
        )
        assert len(win.sym["primitives"]) == before_n + 1
        win.scene.selected_prim_indices = {before_n}

        # Undo removes the primitive; selection must be pruned so context menu / text edit won't crash
        win.undo_stack.undo()
        assert len(win.sym["primitives"]) == before_n
        assert before_n not in win.scene.selected_prim_indices
        win._edit_selected_text()  # must not raise IndexError

        # Also test defensive guard if stale index is somehow present
        win.scene.selected_prim_indices = {999}
        win._edit_selected_text()
        assert 999 not in win.scene.selected_prim_indices

        win.undo_stack.setClean()
        win.close()
        app.processEvents()
    print("OK: SymbolEditor undo prunes stale selection indices (no IndexError)")


def test_gui_sync_isolation_unique_wire_ids_and_confinement() -> None:
    app = _qapp()
    with tempfile.TemporaryDirectory() as td:
        ws = create_workspace(Path(td), "sync_ws", se.starter_doc_for_template("blank").to_json_string())
        sch_a = ws.create_schematic("A", se.starter_doc_for_template("blank").to_json_string())
        sch_b = ws.create_schematic("B", se.starter_doc_for_template("blank").to_json_string())

        ws_win = mixsim_app.WorkspaceWindow(ws)
        # Open ONLY A.json
        ws_win.open_schematic(sch_a)
        bridge = ws_win.gui_sync
        assert bridge is not None

        # 1. Remote edit targeting unopened B.json must NOT fall back to A.json
        res_b = bridge.apply_remote_command(
            {
                "cmd": "schematic.sync",
                "path": "schematics/B.json",
                "op": "place_instance",
                "args": {"id": "R99", "symbol_id": "R", "value": "999k", "position": {"x": 0, "y": 0}},
            }
        )
        assert res_b == {"applied": False, "reason": "schematic_not_open"}, f"Unexpected: {res_b}"
        _win_a, tab_a = bridge._find_tab("schematics/A.json")
        assert tab_a is not None
        assert not any(c.id == "R99" for c in tab_a.doc.components), "B.json edit leaked into A.json!"

        # 2. Multi-segment orthogonal wire in A.json must get unique wire IDs
        res_w = bridge.apply_remote_command(
            {
                "cmd": "schematic.sync",
                "path": "schematics/A.json",
                "op": "add_wire",
                "args": {"start": {"x": 0, "y": 0}, "end": {"x": 80, "y": 40}, "orthogonal": True},
            }
        )
        assert res_w["applied"] is True
        wids = res_w["wire_ids"]
        assert len(wids) == 2 and len(set(wids)) == 2, f"Duplicate wire IDs: {wids}"

        # 3. Path traversal via ui.open_view must be rejected
        try:
            bridge.apply_remote_command({"cmd": "ui.open_view", "view": "schematic", "path": "../outside.json"})
            raise AssertionError("Expected PATH_TRAVERSAL error")
        except ValueError as exc:
            assert "PATH_TRAVERSAL" in str(exc)

        # 4. Failed schematic.apply_batch rolls back earlier ops in the same macro
        count_before = len(tab_a.doc.components)
        try:
            bridge.apply_remote_command(
                {
                    "cmd": "schematic.apply_batch",
                    "path": "schematics/A.json",
                    "ops": [
                        {"op": "place_instance", "id": "R10", "symbol_id": "R", "value": "1k", "position": {"x": 0, "y": 0}},
                        {"op": "connect_pins", "from_id": "R10", "from_pin": "1", "to_id": "NO_SUCH_COMP", "to_pin": "1"},
                    ],
                }
            )
            raise AssertionError("Expected batch failure")
        except ValueError:
            pass
        assert len(tab_a.doc.components) == count_before, "Partial batch was not rolled back!"

        tab_a.undo_stack.setClean()
        ws_win.close()
        app.processEvents()
    print("OK: gui_sync schematic isolation, unique wire IDs, path confinement, and batch rollback")


def test_waveform_group_labeled_first_preference() -> None:
    wf = wv.WaveformData()
    wf.analog = [
        wv.AnalogTraceData(name="v(vout)", is_scale=False, is_complex=False, real=wv.np.array([0.0, 1.0]), visible=True),
        wv.AnalogTraceData(name="v(n001)", is_scale=False, is_complex=False, real=wv.np.array([0.0, 0.5]), visible=True),
    ]
    wf.user_labels = {"vout"}
    split_on = wv._build_default_entries(wf, group_labeled_first=True)
    split_off = wv._build_default_entries(wf, group_labeled_first=False)
    assert any(e.kind == "group" and e.name == "Others" for e in split_on)
    assert not any(e.kind == "group" and e.name == "Others" for e in split_off)
    print("OK: WaveformAnalyzer group_labeled_first preference respected")


def test_mcp_server_framing_and_malformed_requests() -> None:
    server = mcp.MixSimMcpServer()

    # Non-dict params should return -32602 instead of crashing with AttributeError
    r1 = server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": []})
    assert r1 is not None and r1["error"]["code"] == -32602

    # Non-string method should return -32600
    r2 = server.handle_request({"jsonrpc": "2.0", "id": 2, "method": 123})
    assert r2 is not None and r2["error"]["code"] == -32600

    # Any notification (without "id") must return None (no response)
    r3 = server.handle_request({"jsonrpc": "2.0", "method": "custom/notify", "params": {}})
    assert r3 is None

    # Content-Type before Content-Length must parse cleanly in framed mode
    body = b'{"jsonrpc":"2.0","id":7,"method":"ping"}'
    raw = (
        b"Content-Type: application/vscode-jsonrpc; charset=utf-8\r\n"
        + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        + body
    )
    msg, framed = mcp._read_message(io.BytesIO(raw))
    assert framed is True and msg == {"jsonrpc": "2.0", "id": 7, "method": "ping"}

    # Negative Content-Length must raise ValueError
    try:
        mcp._read_message(io.BytesIO(b"Content-Length: -5\r\n\r\n"))
        raise AssertionError("Expected ValueError for negative Content-Length")
    except ValueError:
        pass
    print("OK: MCP server framing, header order, and malformed JSON-RPC handling")


def test_cli_arg_errors_and_dry_run() -> None:
    cli = find_cli_exe()
    assert cli.exists(), f"mixsim-cli not found: {cli}"

    # 1. Missing option value / invalid number must exit 2 cleanly (not abort/terminate)
    p1 = subprocess.run([str(cli), "--max-dt", "not_a_number"], capture_output=True, text=True, encoding="utf-8", env=cli_env())
    assert p1.returncode == 2, f"Expected rc=2, got {p1.returncode}: {p1.stderr}"

    p2 = subprocess.run([str(cli), "--schematic"], capture_output=True, text=True, encoding="utf-8", env=cli_env())
    assert p2.returncode == 2, f"Expected rc=2, got {p2.returncode}: {p2.stderr}"

    # 2. workspace.create --dry-run must NOT create files on disk
    with tempfile.TemporaryDirectory() as td:
        target = Path(td) / "should_not_exist"
        args_json = json.dumps({"path": str(target), "name": "dry_ws"})
        p3 = subprocess.run(
            [str(cli), "tool", "--name", "workspace.create", "--dry-run", "--args", args_json],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=cli_env(),
        )
        assert p3.returncode == 0, f"dry-run failed: {p3.stdout}\n{p3.stderr}"
        env = json.loads(p3.stdout)
        assert env["ok"] is True and env["data"]["dry_run"] is True
        assert not target.exists(), "workspace.create --dry-run mutated the filesystem!"
    print("OK: CLI argument error handling & workspace.create --dry-run")


if __name__ == "__main__":
    test_workspace_new_symbol_retained_and_compound_rename()
    test_symbol_editor_undo_prunes_stale_selection()
    test_gui_sync_isolation_unique_wire_ids_and_confinement()
    test_waveform_group_labeled_first_preference()
    test_mcp_server_framing_and_malformed_requests()
    test_cli_arg_errors_and_dry_run()
    print("ALL V0.2.0 BUGFIX REGRESSION TESTS PASSED")
