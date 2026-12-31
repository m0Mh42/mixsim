#!/usr/bin/env python3
"""Thin stdlib-only MCP stdio server wrapping `mixsim-cli tool` and JSON Schemas.

Supports MCP JSON-RPC 2.0 over stdio (both newline-delimited JSON and
Content-Length framing). Zero third-party dependencies.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional

_ROOT = Path(__file__).resolve().parent.parent
_MANIFEST_PATH = _ROOT / "schemas" / "tools_manifest.json"
_PROTOCOL_VERSION = "2024-11-05"


def _find_cli() -> Path:
    override = os.environ.get("MIXSIM_CLI")
    if override:
        return Path(override)
    name = "mixsim-cli.exe" if sys.platform == "win32" else "mixsim-cli"
    for cand in (_ROOT / "bin" / name, _ROOT / "build" / name):
        if cand.exists():
            return cand
    return _ROOT / "build" / name


def _cli_env() -> dict[str, str]:
    env = dict(os.environ)
    if sys.platform == "win32":
        cur_path = env.get("PATH", "")
        extras = [
            str(_ROOT / "bin"),
            str(_ROOT / "verilator" / "bin"),
            "C:/tools/msys64/mingw64/bin",
            "C:/msys64/ucrt64/bin",
            "C:/msys64/mingw64/bin",
            "D:/msys64/ucrt64/bin",
            "D:/msys64/mingw64/bin",
            "D:/Program-Files/verilator/oss-cad-suite/bin",
        ]
        add = [p for p in extras if Path(p).is_dir() and p not in cur_path]
        if add:
            env["PATH"] = ";".join(add) + ";" + cur_path
        if "SPICE_SCRIPTS" not in env:
            for scripts in (
                _ROOT / "share" / "ngspice" / "scripts",
                Path("C:/tools/msys64/mingw64/share/ngspice/scripts"),
                Path("C:/msys64/ucrt64/share/ngspice/scripts"),
                Path("C:/msys64/mingw64/share/ngspice/scripts"),
                Path("D:/msys64/ucrt64/share/ngspice/scripts"),
                Path("D:/msys64/mingw64/share/ngspice/scripts"),
            ):
                if scripts.is_dir():
                    env["SPICE_SCRIPTS"] = str(scripts)
                    break
    return env


def _load_manifest() -> dict[str, Any]:
    cli = _find_cli()
    if cli.exists():
        try:
            proc = subprocess.run(
                [str(cli), "tools-list"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_cli_env(),
                timeout=15,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                env = json.loads(proc.stdout)
                if env.get("ok") and isinstance(env.get("data"), dict):
                    return env["data"]
        except Exception:
            pass
    if _MANIFEST_PATH.is_file():
        return json.loads(_MANIFEST_PATH.read_text(encoding="utf-8"))
    return {"schema_version": 2, "tools": []}


def _safe_mcp_name(dot_name: str) -> str:
    return dot_name.replace(".", "_")


class MixSimMcpServer:
    def __init__(self, default_workspace: Optional[str] = None) -> None:
        self.default_workspace = default_workspace
        manifest = _load_manifest()
        self._raw_tools: list[dict[str, Any]] = list(manifest.get("tools", []))
        self._name_map: dict[str, str] = {}
        for t in self._raw_tools:
            dot = t["name"]
            self._name_map[dot] = dot
            self._name_map[_safe_mcp_name(dot)] = dot

    def _call_cli(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        cli = _find_cli()
        if not cli.exists():
            return {
                "ok": False,
                "command": tool_name,
                "data": {},
                "warnings": [],
                "errors": [{"code": "TOOL_ERROR", "message": f"mixsim-cli not found: {cli}"}],
            }
        ws = args.get("workspace") or self.default_workspace
        cmd = [str(cli), "tool", "--name", tool_name]
        if ws:
            cmd.extend(["--workspace", str(ws)])
        tmp_path: Optional[Path] = None
        try:
            fd, tmp = tempfile.mkstemp(prefix="mixsim_mcp_", suffix=".json")
            tmp_path = Path(tmp)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(args, f)
            cmd.extend(["--args-file", str(tmp_path)])
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_cli_env(),
                timeout=120,
            )
            raw = proc.stdout.strip()
            if raw:
                return json.loads(raw)
            return {
                "ok": False,
                "command": tool_name,
                "data": {},
                "warnings": [],
                "errors": [{"code": "TOOL_ERROR", "message": (proc.stderr or f"exit {proc.returncode}").strip()}],
            }
        except Exception as exc:
            return {
                "ok": False,
                "command": tool_name,
                "data": {},
                "warnings": [],
                "errors": [{"code": "TOOL_ERROR", "message": str(exc)}],
            }
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

    def handle_request(self, req: dict[str, Any]) -> Optional[dict[str, Any]]:
        raw_method = req.get("method")
        has_id = "id" in req
        req_id = req.get("id")
        if not isinstance(raw_method, str) or not raw_method:
            if not has_id:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32600, "message": "Invalid Request: 'method' must be a non-empty string"},
            }
        method = raw_method
        raw_params = req.get("params")
        if raw_params is None:
            params: dict[str, Any] = {}
        elif isinstance(raw_params, dict):
            params = raw_params
        else:
            if not has_id:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: expected object"},
            }

        if not has_id:
            return None

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": _PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "mixsim-mcp", "version": "1.0.0"},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            tools = []
            for t in self._raw_tools:
                dot = t["name"]
                schema = t.get("input_schema") or {"type": "object", "properties": {}}
                tools.append({
                    "name": _safe_mcp_name(dot),
                    "description": f"[{dot}] {t.get('description', '')}".strip(),
                    "inputSchema": schema,
                })
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}

        if method == "tools/call":
            raw_name = params.get("name", "")
            tool_args = params.get("arguments") or {}
            canonical = self._name_map.get(raw_name, raw_name)
            env = self._call_cli(canonical, tool_args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(env, indent=2)}],
                    "isError": not bool(env.get("ok", False)),
                },
            }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }


def _read_message(stream: Any) -> tuple[Optional[dict[str, Any]], bool]:
    """Read one JSON-RPC message; returns (message, used_content_length)."""
    while True:
        line = stream.readline()
        if not line:
            return None, False
        stripped = line.strip()
        if not stripped:
            continue
        low = stripped.lower()
        if low.startswith(b"content-length:") or low.startswith(b"content-type:"):
            length: Optional[int] = None
            if low.startswith(b"content-length:"):
                length = int(stripped.split(b":", 1)[1].strip())
            while True:
                hdr = stream.readline()
                if not hdr or hdr.strip() == b"":
                    break
                h_strip = hdr.strip()
                if h_strip.lower().startswith(b"content-length:"):
                    length = int(h_strip.split(b":", 1)[1].strip())
            if length is None or length < 0:
                raise ValueError("Invalid or missing Content-Length header")
            body = stream.read(length)
            return json.loads(body.decode("utf-8")), True
        return json.loads(stripped.decode("utf-8")), False


def _write_message(stream: Any, msg: dict[str, Any], use_content_length: bool) -> None:
    payload = json.dumps(msg, separators=(",", ":")).encode("utf-8")
    if use_content_length:
        header = f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii")
        stream.write(header + payload)
    else:
        stream.write(payload + b"\n")
    stream.flush()


def main(argv: Optional[list[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    default_ws: Optional[str] = None
    i = 0
    while i < len(args):
        if args[i] == "--workspace" and i + 1 < len(args):
            default_ws = args[i + 1]
            i += 2
        else:
            i += 1
    server = MixSimMcpServer(default_workspace=default_ws)
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    while True:
        try:
            msg, framed = _read_message(stdin)
        except (json.JSONDecodeError, ValueError, UnicodeDecodeError) as exc:
            _write_message(
                stdout,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}},
                False,
            )
            continue
        if msg is None:
            break
        if not isinstance(msg, dict):
            _write_message(
                stdout,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: expected object"}},
                framed,
            )
            continue
        try:
            resp = server.handle_request(msg)
        except Exception as exc:
            resp = (
                {
                    "jsonrpc": "2.0",
                    "id": msg.get("id"),
                    "error": {"code": -32603, "message": f"Internal error: {exc}"},
                }
                if "id" in msg
                else None
            )
        if resp is not None:
            _write_message(stdout, resp, framed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
