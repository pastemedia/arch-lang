"""Portable .archpkg ZIP packager with SHA-256 manifest & security validation (Spec §10, §14)."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from . import __version__

MAX_ARCHIVE_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB bomb guard
MAX_COMPRESSION_RATIO = 100.0


class PackageSecurityError(ValueError):
    """Raised when a .archpkg fails security, traversal, or integrity checks."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pack_project(
    entry_arch: Path,
    out_pkg: Path,
    *,
    semantic_hash: str,
    extra_files: list[Path] | None = None,
) -> dict[str, Any]:
    """Bundle an ArchLang source file and optional assets into a verified .archpkg ZIP."""
    entry_bytes = entry_arch.read_bytes()
    files_manifest: list[dict[str, Any]] = []

    out_pkg.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_pkg, "w", zipfile.ZIP_DEFLATED) as zf:
        entry_rel = f"src/{entry_arch.name}"
        zf.writestr(entry_rel, entry_bytes)
        files_manifest.append(
            {
                "path": entry_rel,
                "size_bytes": len(entry_bytes),
                "sha256": _sha256_bytes(entry_bytes),
            }
        )

        for ef in extra_files or []:
            if not ef.is_file():
                continue
            eb = ef.read_bytes()
            erel = f"assets/{ef.name}"
            zf.writestr(erel, eb)
            files_manifest.append(
                {
                    "path": erel,
                    "size_bytes": len(eb),
                    "sha256": _sha256_bytes(eb),
                }
            )

        manifest = {
            "schema": "archpkg/0.3",
            "compiler_version": __version__,
            "entry": entry_rel,
            "semantic_hash": semantic_hash,
            "coordinate_frame": {"x": "east", "y": "north", "z": "up", "handedness": "right"},
            "files": files_manifest,
        }
        zf.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return manifest


def _read_zip_entry_bounded(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    remaining_budget: int,
) -> bytes:
    """Read a ZIP member incrementally enforcing real (unspoofable) byte and ratio limits."""
    chunks: list[bytes] = []
    total = 0
    chunk_size = 64 * 1024
    with zf.open(info, "r") as stream:
        while True:
            chunk = stream.read(chunk_size)
            if not chunk:
                break
            total += len(chunk)
            if total > remaining_budget:
                raise PackageSecurityError(
                    f"Archive uncompressed content exceeds {MAX_ARCHIVE_UNCOMPRESSED_BYTES} byte limit"
                )
            if info.compress_size > 0 and (total / info.compress_size) > MAX_COMPRESSION_RATIO:
                raise PackageSecurityError(
                    f"Suspicious compression ratio on entry {info.filename!r} (possible decompression bomb)"
                )
            chunks.append(chunk)
    return b"".join(chunks)


def validate_and_unpack_pkg(pkg_path: Path, dest_dir: Path) -> dict[str, Any]:
    """Validate a .archpkg against traversal/bomb/tampering attacks and unpack safely."""
    with zipfile.ZipFile(pkg_path, "r") as zf:
        seen_names: set[str] = set()
        total_header_size = 0
        infos_by_name: dict[str, zipfile.ZipInfo] = {}

        for info in zf.infolist():
            name = info.filename
            # Duplicate entry check
            if name in seen_names:
                raise PackageSecurityError(f"Duplicate archive entry rejected: {name!r}")
            seen_names.add(name)
            infos_by_name[name] = info

            # Path traversal / absolute path / Windows drive & backslash check
            norm = name.replace("\\", "/")
            if (
                name.startswith("/")
                or name.startswith("\\")
                or (len(norm) >= 2 and norm[1] == ":")
                or ".." in PurePosixPath(norm).parts
            ):
                raise PackageSecurityError(f"Path traversal rejected in archive entry: {name!r}")

            # Symlink check (Unix mode 0o120000 in upper 16 bits of external_attr)
            unix_mode = info.external_attr >> 16
            if (unix_mode & 0o170000) == 0o120000:
                raise PackageSecurityError(f"Symlink entry rejected in archive: {name!r}")

            # Preliminary header-based decompression bomb guard (enforced again during streaming read)
            total_header_size += info.file_size
            if total_header_size > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                raise PackageSecurityError(
                    f"Archive uncompressed size ({total_header_size} bytes) exceeds 50 MB limit"
                )
            if info.compress_size > 0 and (info.file_size / info.compress_size) > MAX_COMPRESSION_RATIO:
                raise PackageSecurityError(
                    f"Suspicious compression ratio on entry {name!r} (possible decompression bomb)"
                )

        if "manifest.json" not in seen_names:
            raise PackageSecurityError("Archive missing required 'manifest.json'")

        remaining_budget = MAX_ARCHIVE_UNCOMPRESSED_BYTES
        manifest_bytes = _read_zip_entry_bounded(zf, infos_by_name["manifest.json"], remaining_budget)
        remaining_budget -= len(manifest_bytes)

        manifest = json.loads(manifest_bytes.decode("utf-8"))
        if manifest.get("schema") != "archpkg/0.3":
            raise PackageSecurityError(f"Unsupported manifest schema: {manifest.get('schema')!r}")

        manifest_files = manifest.get("files", [])
        listed_paths = {fentry["path"] for fentry in manifest_files}

        # Reject unlisted non-directory entries so untrusted payloads cannot bypass SHA-256 checks
        for info in zf.infolist():
            if info.is_dir() or info.filename == "manifest.json":
                continue
            if info.filename not in listed_paths:
                raise PackageSecurityError(
                    f"Unlisted archive entry not covered by manifest.json: {info.filename!r}"
                )

        # Read and verify SHA-256 hashes of all listed files with bounded decompression
        verified_data: dict[str, bytes] = {"manifest.json": manifest_bytes}
        for fentry in manifest_files:
            fpath = fentry["path"]
            if fpath not in infos_by_name:
                raise PackageSecurityError(f"Manifest file missing from archive: {fpath!r}")
            data = _read_zip_entry_bounded(zf, infos_by_name[fpath], remaining_budget)
            remaining_budget -= len(data)
            actual = _sha256_bytes(data)
            if actual != fentry["sha256"]:
                raise PackageSecurityError(f"SHA-256 mismatch for {fpath!r}")
            verified_data[fpath] = data

        # Safe extraction using strict Path.is_relative_to containment check
        dest_dir.mkdir(parents=True, exist_ok=True)
        resolved_root = dest_dir.resolve()
        for info in zf.infolist():
            target = (dest_dir / info.filename.replace("\\", "/")).resolve()
            if not target.is_relative_to(resolved_root):
                raise PackageSecurityError(f"Escaping path rejected: {info.filename!r}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(verified_data[info.filename])

        return manifest
