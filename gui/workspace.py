"""Lightweight folder-based workspace and project management for MixSim."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

WORKSPACE_FILE = "mixsim_workspace.json"
WORKSPACE_FILE_V2 = "workspace.json"
SPICE_EXTS = (".lib", ".sub", ".cir", ".sp", ".mod", ".inc")
VERILOG_EXTS = (".v", ".sv")
_INVALID_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_ROOT = Path(__file__).resolve().parent.parent


def default_bridge_params() -> dict[str, float]:
    return {
        "vil": 0.8,
        "vih": 2.0,
        "vol": 0.0,
        "voh": 3.3,
        "t_rise": 1e-9,
        "t_fall": 1e-9,
        "r_out": 50.0,
        "rise_delay": 1e-9,
        "fall_delay": 1e-9,
    }


def default_sim_params() -> dict[str, Any]:
    return {
        "preset": "default",
        "auto_fallback": True,
        "clk_hz": 0.0,
        "max_dt": 0.0,
    }


def find_cli_exe() -> Path:
    name = "mixsim-cli.exe" if sys.platform == "win32" else "mixsim-cli"
    for cand in (_ROOT / "bin" / name, _ROOT / "build" / name):
        if cand.exists():
            return cand
    return _ROOT / "build" / name


def cli_env() -> dict[str, str]:
    env = dict(os.environ)
    if sys.platform == "win32":
        cur_path = env.get("PATH", "")
        extras = [
            str(_ROOT / "bin"),
            str(_ROOT / "verilator" / "bin"),
            "C:/msys64/ucrt64/bin",
            "D:/msys64/ucrt64/bin",
            "C:/msys64/mingw64/bin",
            "D:/msys64/mingw64/bin",
            "C:/tools/msys64/mingw64/bin",
            "D:/Program-Files/verilator/oss-cad-suite/bin",
        ]
        add = [p for p in extras if Path(p).is_dir() and p not in cur_path]
        if add:
            env["PATH"] = ";".join(add) + ";" + cur_path
        if "SPICE_SCRIPTS" not in env:
            for scripts in (
                _ROOT / "share" / "ngspice" / "scripts",
                Path("C:/msys64/ucrt64/share/ngspice/scripts"),
                Path("D:/msys64/ucrt64/share/ngspice/scripts"),
                Path("C:/msys64/mingw64/share/ngspice/scripts"),
                Path("D:/msys64/mingw64/share/ngspice/scripts"),
                Path("C:/tools/msys64/mingw64/share/ngspice/scripts"),
            ):
                if scripts.is_dir():
                    env["SPICE_SCRIPTS"] = str(scripts)
                    break
    return env


def run_mixsim_tool(
    command: str,
    args: Optional[dict[str, Any]] = None,
    workspace_dir: Optional[Path] = None,
    timeout: int = 30,
) -> dict[str, Any]:
    """Invoke `mixsim-cli tool --name <command>` and return the parsed tool envelope."""
    cli = find_cli_exe()
    if not cli.exists():
        return {
            "ok": False,
            "command": command,
            "data": {},
            "warnings": [],
            "errors": [{"code": "TOOL_ERROR", "message": f"mixsim-cli not found: {cli}"}],
        }
    cmd = [str(cli), "tool", "--name", command]
    if workspace_dir is not None:
        cmd.extend(["--workspace", str(workspace_dir)])
    tmp_path: Optional[Path] = None
    try:
        if args:
            # Pass args via temp file to avoid Windows cmdline quoting/length issues.
            fd, tmp = tempfile.mkstemp(prefix="mixsim_args_", suffix=".json")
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
            env=cli_env(),
            timeout=timeout,
        )
        raw = proc.stdout.strip()
        if raw:
            return json.loads(raw)
        return {
            "ok": False,
            "command": command,
            "data": {},
            "warnings": [],
            "errors": [{"code": "TOOL_ERROR", "message": (proc.stderr or f"exit {proc.returncode}").strip()}],
        }
    except Exception as exc:
        return {
            "ok": False,
            "command": command,
            "data": {},
            "warnings": [],
            "errors": [{"code": "TOOL_ERROR", "message": str(exc)}],
        }
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def atomic_write_text(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    tmp_path = Path(tmp)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def set_window_app_id(
    widget: object,
    app_id: str,
    icon_path: Optional[Path] = None,
    display_name: Optional[str] = None,
) -> bool:
    """Assign a per-window Windows AppUserModelID so taskbar buttons stay separate."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import POINTER, Structure, byref, c_ubyte, c_uint16, c_uint32, c_uint64, c_void_p, c_wchar_p, cast, windll
        from ctypes.wintypes import HWND

        class _GUID(Structure):
            _fields_ = [
                ("Data1", c_uint32),
                ("Data2", c_uint16),
                ("Data3", c_uint16),
                ("Data4", c_ubyte * 8),
            ]

        class _PROPERTYKEY(Structure):
            _fields_ = [("fmtid", _GUID), ("pid", c_uint32)]

        class _PROPVARIANT(Structure):
            _fields_ = [
                ("vt", c_uint16),
                ("wReserved1", c_uint16),
                ("wReserved2", c_uint16),
                ("wReserved3", c_uint16),
                ("pwszVal", c_wchar_p),
                ("_pad", c_uint64),
            ]

        iid_store = _GUID(0x886D8EEB, 0x8CF2, 0x4446, (c_ubyte * 8)(0x8D, 0x02, 0xCD, 0xBA, 0x1D, 0xBD, 0xCF, 0x99))
        fmt_aumid = _GUID(0x9F4C2855, 0x9F79, 0x4B39, (c_ubyte * 8)(0xA8, 0xD0, 0xE1, 0xD4, 0x2D, 0xE1, 0xD5, 0xF3))

        hwnd = int(widget.winId())  # type: ignore[attr-defined]
        store = c_void_p()
        sh_get = windll.shell32.SHGetPropertyStoreForWindow
        sh_get.argtypes = [HWND, c_void_p, POINTER(c_void_p)]
        sh_get.restype = ctypes.c_long
        if sh_get(HWND(hwnd), byref(iid_store), byref(store)) != 0 or not store.value:
            return False

        vtable = cast(store, POINTER(POINTER(c_void_p))).contents
        set_value = ctypes.WINFUNCTYPE(ctypes.c_long, c_void_p, POINTER(_PROPERTYKEY), POINTER(_PROPVARIANT))(vtable[6])
        commit = ctypes.WINFUNCTYPE(ctypes.c_long, c_void_p)(vtable[7])
        release = ctypes.WINFUNCTYPE(c_uint32, c_void_p)(vtable[2])

        def _put(pid: int, text: str) -> None:
            key = _PROPERTYKEY(fmt_aumid, pid)
            pv = _PROPVARIANT()
            pv.vt = 31  # VT_LPWSTR
            pv.pwszVal = text
            set_value(store, byref(key), byref(pv))

        try:
            _put(5, app_id)  # PKEY_AppUserModel_ID
            if icon_path is not None and icon_path.is_file():
                _put(3, str(icon_path.resolve()))  # PKEY_AppUserModel_RelaunchIconResource
            if display_name:
                _put(4, display_name)  # PKEY_AppUserModel_RelaunchDisplayNameResource
            return commit(store) == 0
        finally:
            release(store)
    except Exception:
        return False


def _safe_stem(name: str, strip_ext: tuple[str, ...] = ()) -> str:
    s = name.strip()
    for ext in strip_ext:
        if s.lower().endswith(ext.lower()):
            s = s[: -len(ext)]
            break
    if not s or s in (".", "..") or _INVALID_NAME_RE.search(s):
        raise ValueError(f"Invalid name: {name!r}")
    return s


def _safe_verilog_id(stem: str) -> str:
    ident = re.sub(r"[^A-Za-z0-9_]", "_", stem)
    if not ident or ident[0].isdigit():
        ident = "mod_" + ident
    return ident


def _sanitize_symbol_filename(sym_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", sym_id) + ".symbol.json"


def _has_manifest(folder: Path) -> bool:
    return (folder / WORKSPACE_FILE_V2).is_file() or (folder / WORKSPACE_FILE).is_file()


@dataclass
class Workspace:
    root: Path
    name: str
    active_schematic: str = ""
    open_schematics: list[str] = field(default_factory=list)
    is_legacy: bool = False
    library_paths: list[str] = field(default_factory=lambda: ["symbols"])
    spice_model_paths: list[str] = field(default_factory=lambda: ["models/spice"])
    verilog_model_paths: list[str] = field(default_factory=lambda: ["models/verilog"])
    runs_dir: str = "runs"
    default_sim: dict[str, Any] = field(default_factory=default_sim_params)
    default_bridge: dict[str, float] = field(default_factory=default_bridge_params)

    @property
    def manifest_path(self) -> Path:
        return self.root / (WORKSPACE_FILE if self.is_legacy else WORKSPACE_FILE_V2)

    @property
    def schematics_dir(self) -> Path:
        return self.root / "schematics"

    @property
    def symbols_dir(self) -> Path:
        first = self.library_paths[0] if self.library_paths else "symbols"
        return self.root / first

    @property
    def spice_models_dir(self) -> Path:
        first = self.spice_model_paths[0] if self.spice_model_paths else "models/spice"
        return self.root / first

    @property
    def verilog_models_dir(self) -> Path:
        first = self.verilog_model_paths[0] if self.verilog_model_paths else "models/verilog"
        return self.root / first

    @property
    def rtl_dir(self) -> Path:
        return self.root / "rtl"

    @property
    def sim_dir(self) -> Path:
        return self.root / "sim"

    @property
    def runs_path(self) -> Path:
        return self.root / self.runs_dir

    def ensure_dirs(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.schematics_dir.mkdir(exist_ok=True)
        self.rtl_dir.mkdir(exist_ok=True)
        self.sim_dir.mkdir(exist_ok=True)
        for rel in self.library_paths:
            d = self.resolve_confined_path(rel)
            d.mkdir(parents=True, exist_ok=True)
        for rel in self.spice_model_paths:
            d = self.resolve_confined_path(rel)
            d.mkdir(parents=True, exist_ok=True)
        for rel in self.verilog_model_paths:
            d = self.resolve_confined_path(rel)
            d.mkdir(parents=True, exist_ok=True)
        self.resolve_confined_path(self.runs_dir).mkdir(parents=True, exist_ok=True)

    def _is_inside(self, path: Path) -> bool:
        try:
            path.resolve().relative_to(self.root.resolve())
            return True
        except ValueError:
            return False

    def is_path_confined(self, path: Path) -> bool:
        return self._is_inside(path)

    def resolve_confined_path(self, rel_or_abs: str | Path) -> Path:
        raw = str(rel_or_abs).strip()
        if not raw:
            raise ValueError("Empty path is not allowed.")
        p = Path(raw)
        cand = (p if p.is_absolute() else (self.root / p)).resolve()
        if not self._is_inside(cand):
            raise ValueError(f"Path escapes workspace root: {raw}")
        return cand

    def save(self) -> None:
        self.ensure_dirs()
        if self.is_legacy:
            data = {
                "version": 1,
                "name": self.name,
                "active_schematic": self.active_schematic,
                "open_schematics": list(self.open_schematics),
            }
        else:
            data = {
                "schema_version": 2,
                "name": self.name,
                "active_schematic": self.active_schematic,
                "open_schematics": list(self.open_schematics),
                "library_paths": list(self.library_paths),
                "model_paths": {
                    "spice": list(self.spice_model_paths),
                    "verilog": list(self.verilog_model_paths),
                },
                "default_sim": dict(self.default_sim),
                "default_bridge": dict(self.default_bridge),
                "runs_dir": self.runs_dir,
            }
        atomic_write_text(self.manifest_path, json.dumps(data, indent=2) + "\n")

    def _collect_files(self, rel_dirs: list[str], predicate) -> list[Path]:
        found: dict[Path, Path] = {}
        for rel in rel_dirs:
            try:
                d = self.resolve_confined_path(rel)
            except ValueError:
                continue
            if not d.is_dir():
                continue
            for p in d.rglob("*"):
                if p.is_file() and predicate(p):
                    rp = p.resolve()
                    found[rp] = rp
        return sorted(found.values(), key=lambda p: p.name.lower())

    def list_symbols(self) -> list[Path]:
        return self._collect_files(
            self.library_paths,
            lambda p: p.name.lower().endswith(".symbol.json"),
        )

    def load_symbol_definitions(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for p in self.list_symbols():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("id"):
                    data = dict(data)
                    data["_file_path"] = str(p)
                    out.append(data)
            except Exception:
                continue
        return out

    def list_spice_models(self) -> list[Path]:
        return self._collect_files(
            self.spice_model_paths,
            lambda p: p.suffix.lower() in SPICE_EXTS,
        )

    def list_verilog_models(self) -> list[Path]:
        dirs = list(self.verilog_model_paths)
        if "rtl" not in dirs:
            dirs.append("rtl")
        return self._collect_files(dirs, lambda p: p.suffix.lower() in VERILOG_EXTS)

    def list_schematics(self) -> list[Path]:
        if not self.schematics_dir.is_dir():
            return []
        return sorted(
            (p for p in self.schematics_dir.glob("*.json") if p.is_file()),
            key=lambda p: p.name.lower(),
        )

    def list_rtl(self) -> list[Path]:
        return self.list_verilog_models()

    def list_sim_results(self) -> list[Path]:
        dirs = [self.runs_dir]
        if self.runs_dir != "sim":
            dirs.append("sim")
        return self._collect_files(
            dirs,
            lambda p: (
                p.suffix.lower() in (".bin", ".mxsw")
                or p.name.lower().endswith(".gtkw.json")
            ),
        )

    def list_runs(self) -> list[Path]:
        return self.list_sim_results()

    def active_schematic_path(self) -> Optional[Path]:
        if self.active_schematic:
            p = (self.root / self.active_schematic).resolve()
            if p.is_file() and self._is_inside(p):
                return p
        schs = self.list_schematics()
        return schs[0] if schs else None

    def set_open_schematics(self, paths: list[Path]) -> None:
        rels: list[str] = []
        root_res = self.root.resolve()
        for p in paths:
            if self._is_inside(p):
                rel = p.resolve().relative_to(root_res).as_posix()
                if rel not in rels:
                    rels.append(rel)
        self.open_schematics = rels
        self.save()

    def open_schematic_paths(self) -> list[Path]:
        out: list[Path] = []
        for rel in self.open_schematics:
            p = (self.root / rel).resolve()
            if p.is_file() and self._is_inside(p):
                out.append(p)
        return out

    def set_active_schematic(self, path: Path) -> None:
        if self._is_inside(path):
            rel = path.resolve().relative_to(self.root.resolve()).as_posix()
            self.active_schematic = rel
            if rel not in self.open_schematics:
                self.open_schematics.append(rel)
            self.save()

    def sim_output_for(self, schematic_path: Optional[Path], fallback_title: str = "sim") -> Path:
        self.sim_dir.mkdir(parents=True, exist_ok=True)
        if schematic_path is not None:
            stem = schematic_path.stem
        else:
            stem = re.sub(r"[^A-Za-z0-9_-]+", "_", fallback_title).strip("_") or "sim"
        return self.sim_dir / f"{stem}.bin"

    def create_schematic(self, name: str, json_text: str) -> Path:
        stem = _safe_stem(name, strip_ext=(".json",))
        self.ensure_dirs()
        target = self.schematics_dir / f"{stem}.json"
        if target.exists():
            raise FileExistsError(f"Schematic already exists: {target.name}")
        target.write_text(json_text, encoding="utf-8")
        self.set_active_schematic(target)
        return target

    def create_verilog(self, name: str) -> Path:
        stem = _safe_stem(name, strip_ext=(".v", ".sv"))
        self.ensure_dirs()
        target = self.rtl_dir / f"{stem}.v"
        if target.exists():
            raise FileExistsError(f"Verilog file already exists: {target.name}")
        mod = _safe_verilog_id(stem)
        target.write_text(
            f"module {mod}(\n"
            f"    input logic clk,\n"
            f"    output logic q\n"
            f");\n"
            f"    always_ff @(posedge clk) q <= ~q;\n"
            f"endmodule\n",
            encoding="utf-8",
        )
        return target

    def save_symbol_dict(self, sym: dict[str, Any], overwrite: bool = True) -> Path:
        sym_id = str(sym.get("id", "")).strip()
        if not sym_id:
            raise ValueError("Symbol ID is required.")
        self.ensure_dirs()
        # Reuse existing file path when updating an existing symbol id.
        dst = self.symbols_dir / _sanitize_symbol_filename(sym_id)
        for existing in self.list_symbols():
            try:
                if json.loads(existing.read_text(encoding="utf-8")).get("id") == sym_id:
                    dst = existing
                    break
            except Exception:
                continue
        if not overwrite and dst.exists():
            raise FileExistsError(f"Symbol already exists: {sym_id}")
        clean = {k: v for k, v in sym.items() if not str(k).startswith("_")}
        atomic_write_text(dst, json.dumps(clean, indent=2) + "\n")
        return dst

    def import_model_file(self, src: Path, kind: str) -> Path:
        if not src.is_file():
            raise FileNotFoundError(f"File not found: {src}")
        self.ensure_dirs()
        if kind == "spice":
            dst_dir = self.resolve_confined_path(self.spice_model_paths[0] if self.spice_model_paths else "models/spice")
        elif kind == "verilog":
            dst_dir = self.resolve_confined_path(self.verilog_model_paths[0] if self.verilog_model_paths else "models/verilog")
        else:
            raise ValueError(f"Unsupported model kind: {kind}")
        dst_dir.mkdir(parents=True, exist_ok=True)
        dst = dst_dir / src.name
        if not self._is_inside(dst):
            raise ValueError(f"Destination escapes workspace: {dst}")
        if dst.resolve() == src.resolve():
            return dst
        if dst.exists():
            raise FileExistsError(f"File already exists in workspace: {dst.name}")
        shutil.copy2(src, dst)
        return dst

    def import_file(self, src: Path) -> Path:
        if not src.is_file():
            raise FileNotFoundError(f"File not found: {src}")
        low = src.name.lower()
        ext = src.suffix.lower()
        self.ensure_dirs()
        if low.endswith(".symbol.json"):
            dst_dir = self.symbols_dir
        elif ext == ".json":
            dst_dir = self.schematics_dir
        elif ext in SPICE_EXTS:
            dst_dir = self.spice_models_dir
        elif ext in VERILOG_EXTS:
            # Preserve legacy rtl/ target for existing import_file callers.
            dst_dir = self.rtl_dir
        else:
            raise ValueError(f"Unsupported project file type: {ext}")
        dst_dir.mkdir(parents=True, exist_ok=True)
        dst = dst_dir / src.name
        if dst.resolve() == src.resolve():
            return dst
        if dst.exists():
            raise FileExistsError(f"File already exists in workspace: {dst.name}")
        shutil.copy2(src, dst)
        return dst

    def rename_file(self, path: Path, new_name: str) -> Path:
        src = path.resolve()
        if not src.is_file() or not self._is_inside(src):
            raise ValueError("File is not inside the active workspace.")
        low_name = src.name.lower()
        if low_name.endswith(".symbol.json"):
            ext = ".symbol.json"
        elif low_name.endswith(".gtkw.json"):
            ext = ".gtkw.json"
        else:
            ext = src.suffix
        stem = _safe_stem(new_name, strip_ext=(ext, src.suffix))
        dst = src.with_name(f"{stem}{ext}")
        if dst == src:
            return src
        if dst.exists():
            raise FileExistsError(f"Target already exists: {dst.name}")
        old_rel = src.relative_to(self.root.resolve()).as_posix()
        new_rel = dst.relative_to(self.root.resolve()).as_posix()
        src.rename(dst)
        changed = False
        if self.active_schematic == old_rel:
            self.active_schematic = new_rel
            changed = True
        if old_rel in self.open_schematics:
            self.open_schematics = [new_rel if r == old_rel else r for r in self.open_schematics]
            changed = True
        if changed:
            self.save()
        return dst

    def delete_file(self, path: Path) -> None:
        src = path.resolve()
        if not src.is_file() or not self._is_inside(src):
            raise ValueError("File is not inside the active workspace.")
        if src == self.manifest_path.resolve():
            raise ValueError("Cannot delete workspace manifest.")
        old_rel = src.relative_to(self.root.resolve()).as_posix()
        src.unlink()
        changed = False
        if old_rel in self.open_schematics:
            self.open_schematics = [r for r in self.open_schematics if r != old_rel]
            changed = True
        if self.active_schematic == old_rel:
            remaining = self.list_schematics()
            self.active_schematic = (
                remaining[0].resolve().relative_to(self.root.resolve()).as_posix()
                if remaining else ""
            )
            changed = True
        if changed:
            self.save()

    def portable_path(self, target: Path, base_dir: Path) -> str:
        """Return a POSIX path relative to base_dir when target lives inside this workspace."""
        resolved = target.resolve()
        if self._is_inside(resolved):
            return os.path.relpath(resolved, base_dir.resolve()).replace("\\", "/")
        return resolved.as_posix()


def create_workspace(
    parent_dir: Path,
    name: str,
    initial_schematic_json: str,
    initial_schematic_name: str = "main",
) -> Workspace:
    safe_name = _safe_stem(name)
    root = parent_dir / safe_name
    if _has_manifest(root):
        raise FileExistsError(f"Workspace already exists at: {root}")
    ws = Workspace(root=root, name=safe_name, is_legacy=False)
    ws.ensure_dirs()
    ws.create_schematic(initial_schematic_name, initial_schematic_json)
    ws.save()
    return ws


def open_workspace(path: Path) -> Workspace:
    p = path.resolve()
    if p.is_file() and p.name in (WORKSPACE_FILE_V2, WORKSPACE_FILE):
        manifest = p
        legacy = p.name == WORKSPACE_FILE
    elif (p / WORKSPACE_FILE_V2).is_file():
        manifest = p / WORKSPACE_FILE_V2
        legacy = False
    elif (p / WORKSPACE_FILE).is_file():
        manifest = p / WORKSPACE_FILE
        legacy = True
    else:
        raise FileNotFoundError(f"No {WORKSPACE_FILE_V2} or {WORKSPACE_FILE} found in {p}")
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    if legacy:
        runs_dir = "sim" if (manifest.parent / "sim").is_dir() else "runs"
        ws = Workspace(
            root=manifest.parent,
            name=str(raw.get("name") or manifest.parent.name),
            active_schematic=str(raw.get("active_schematic", "")),
            open_schematics=[str(x) for x in raw.get("open_schematics", [])],
            is_legacy=True,
            verilog_model_paths=["models/verilog", "rtl"],
            runs_dir=runs_dir,
        )
    else:
        mp = raw.get("model_paths") if isinstance(raw.get("model_paths"), dict) else {}
        ds = default_sim_params()
        if isinstance(raw.get("default_sim"), dict):
            ds.update(raw["default_sim"])
        db = default_bridge_params()
        if isinstance(raw.get("default_bridge"), dict):
            db.update(raw["default_bridge"])
        ws = Workspace(
            root=manifest.parent,
            name=str(raw.get("name") or manifest.parent.name),
            active_schematic=str(raw.get("active_schematic", "")),
            open_schematics=[str(x) for x in raw.get("open_schematics", [])],
            is_legacy=False,
            library_paths=[str(x) for x in (raw.get("library_paths") or ["symbols"])],
            spice_model_paths=[str(x) for x in (mp.get("spice") or ["models/spice"])],
            verilog_model_paths=[str(x) for x in (mp.get("verilog") or ["models/verilog"])],
            runs_dir=str(raw.get("runs_dir") or "runs"),
            default_sim=ds,
            default_bridge=db,
        )
    ws.ensure_dirs()
    return ws


def init_workspace(folder: Path, name: Optional[str] = None) -> Workspace:
    root = folder.resolve()
    if _has_manifest(root):
        return open_workspace(root)
    ws_name = _safe_stem(name or root.name)
    ws = Workspace(root=root, name=ws_name, is_legacy=False)
    ws.ensure_dirs()
    schs = ws.list_schematics()
    if schs:
        ws.active_schematic = schs[0].resolve().relative_to(ws.root.resolve()).as_posix()
    ws.save()
    return ws
