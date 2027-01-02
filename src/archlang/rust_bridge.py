"""Python `ctypes` FFI & WebAssembly bridge to the unified Rust kernel (`arch-wasm`).

Loads the compiled `cdylib` (`libarch_wasm.so` / `libarch_wasm.dylib` / `arch_wasm.dll`)
in-process for sub-millisecond syntax, semantic, ArchIR, 2.5D clash, formatting, and
Compact Patch execution, and locates the compiled `wasm32-unknown-unknown` WebAssembly
module (`arch_core.wasm`) for embedding in ArchStudio.

Falls back cleanly to the pure-Python reference compiler when native binaries are absent.
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any, Optional

_BRIDGE_LOCK = threading.Lock()
_LOADED_LIB: Optional[ctypes.CDLL] = None
_LOAD_ATTEMPTED = False


def _candidate_native_paths() -> list[Path]:
    pkg_dir = Path(__file__).resolve().parent
    repo_root = pkg_dir.parent.parent
    if sys.platform == "win32":
        names = ["arch_wasm.dll", "libarch_wasm.dll"]
    elif sys.platform == "darwin":
        names = ["libarch_wasm.dylib"]
    else:
        names = ["libarch_wasm.so"]

    cands: list[Path] = []
    env_p = os.environ.get("ARCHLANG_RUST_LIB")
    if env_p:
        cands.append(Path(env_p))
    for nm in names:
        cands.append(pkg_dir / "assets" / nm)
        cands.append(repo_root / "rust" / "target" / "release" / nm)
        cands.append(repo_root / "rust" / "target" / "debug" / nm)
    return cands


def _candidate_wasm_paths() -> list[Path]:
    pkg_dir = Path(__file__).resolve().parent
    repo_root = pkg_dir.parent.parent
    cands: list[Path] = []
    env_w = os.environ.get("ARCHLANG_WASM_PATH")
    if env_w:
        cands.append(Path(env_w))
    cands.append(pkg_dir / "assets" / "arch_core.wasm")
    cands.append(repo_root / "rust" / "target" / "wasm32-unknown-unknown" / "release" / "arch_wasm.wasm")
    return cands


def _get_lib() -> Optional[ctypes.CDLL]:
    global _LOADED_LIB, _LOAD_ATTEMPTED
    if _LOAD_ATTEMPTED:
        return _LOADED_LIB
    _LOAD_ATTEMPTED = True
    for p in _candidate_native_paths():
        if p.is_file():
            try:
                lib = ctypes.CDLL(str(p))
                lib.arch_result_ptr.argtypes = []
                lib.arch_result_ptr.restype = ctypes.c_void_p
                lib.arch_result_len.argtypes = []
                lib.arch_result_len.restype = ctypes.c_size_t
                for fn_name in ("arch_check_json", "arch_clash_json", "arch_ir_json", "arch_format_source"):
                    fn = getattr(lib, fn_name)
                    fn.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
                    fn.restype = ctypes.c_size_t
                lib.arch_apply_patch_json.argtypes = [
                    ctypes.c_char_p,
                    ctypes.c_size_t,
                    ctypes.c_char_p,
                    ctypes.c_size_t,
                    ctypes.c_char_p,
                    ctypes.c_size_t,
                ]
                lib.arch_apply_patch_json.restype = ctypes.c_size_t
                _LOADED_LIB = lib
                return _LOADED_LIB
            except OSError:
                continue
    return None


def rust_available() -> bool:
    """Return True if the compiled Rust FFI shared library is loaded."""
    return _get_lib() is not None


def get_wasm_bytes() -> Optional[bytes]:
    """Return compiled `wasm32-unknown-unknown` kernel bytes if built or bundled."""
    for p in _candidate_wasm_paths():
        if p.is_file():
            return p.read_bytes()
    return None


def wasm_available() -> bool:
    return any(p.is_file() for p in _candidate_wasm_paths())


def get_wasm_base64() -> Optional[str]:
    raw = get_wasm_bytes()
    if raw is None:
        return None
    return base64.b64encode(raw).decode("ascii")


def _call_single_str(fn_name: str, source: str) -> str:
    lib = _get_lib()
    if lib is None:
        raise RuntimeError("Rust FFI shared library is not available")
    data = source.encode("utf-8")
    with _BRIDGE_LOCK:
        fn = getattr(lib, fn_name)
        n = fn(data, len(data))
        if n == 0:
            return ""
        ptr = lib.arch_result_ptr()
        return ctypes.string_at(ptr, n).decode("utf-8")


def rust_check(source: str) -> dict[str, Any]:
    """Check source via native Rust FFI (with automatic pure-Python fallback)."""
    if rust_available():
        return json.loads(_call_single_str("arch_check_json", source))
    from .sdk import ArchSession
    from .clash import detect_clashes

    sess = ArchSession(source)
    has_err = sess.diags.has_errors()
    ce, cw = 0, 0
    if not has_err and sess.pgeoms:
        cl = detect_clashes(sess.pgeoms[0])
        ce = cl["summary"]["errors"]
        cw = cl["summary"]["warnings"]
    return {
        "ok": not has_err,
        "engine": "python-fallback",
        "version": sess.model.version if sess.model else "1.0",
        "project": sess.pgeoms[0].project_name if sess.pgeoms else "project",
        "revision_id": sess.revision_id,
        "entity_count": len(sess.model.by_uid) if sess.model else 0,
        "levels": len(sess.pgeoms[0].levels) if sess.pgeoms else 0,
        "clash_errors": ce,
        "clash_warnings": cw,
        "diagnostics": sess.diags.to_list(),
    }


def rust_clash(source: str) -> dict[str, Any]:
    """Run 2.5D clash detection via native Rust FFI (with Python fallback)."""
    if rust_available():
        return json.loads(_call_single_str("arch_clash_json", source))
    from .sdk import ArchSession
    from .clash import detect_clashes

    sess = ArchSession(source)
    if sess.diags.has_errors() or not sess.pgeoms:
        return {
            "schema": "archclash/0.2",
            "ok": False,
            "summary": {"errors": 0, "warnings": 0, "info": 0, "total": 0},
            "findings": [],
        }
    return detect_clashes(sess.pgeoms[0])


def rust_ir(source: str) -> dict[str, Any]:
    if rust_available():
        return json.loads(_call_single_str("arch_ir_json", source))
    from .sdk import ArchSession

    return ArchSession(source).ir


def rust_format(source: str) -> str:
    if rust_available():
        out = _call_single_str("arch_format_source", source)
        if out:
            return out
    from .diagnostics import DiagnosticBag
    from .formatter import format_document
    from .parser import parse_source

    diags = DiagnosticBag()
    doc = parse_source(source, "model.arch", diags)
    return format_document(doc)


def rust_apply_patch(
    source: str, patch_dsl: str, host_revision: Optional[str] = None
) -> dict[str, Any]:
    """Apply a Compact Patch string via native Rust FFI (with Python fallback)."""
    lib = _get_lib()
    if lib is not None:
        s_bytes = source.encode("utf-8")
        p_bytes = patch_dsl.encode("utf-8")
        r_bytes = (host_revision or "").encode("utf-8")
        with _BRIDGE_LOCK:
            n = lib.arch_apply_patch_json(
                s_bytes, len(s_bytes), p_bytes, len(p_bytes), r_bytes, len(r_bytes)
            )
            ptr = lib.arch_result_ptr()
            raw = ctypes.string_at(ptr, n).decode("utf-8")
        return json.loads(raw)

    from .sdk import ArchSession

    sess = ArchSession(source)
    res = sess.preview_patch(patch_dsl)
    return res.to_dict()
