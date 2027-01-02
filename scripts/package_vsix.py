#!/usr/bin/env python3
"""Deterministic zero-dependency OpenVSIX (`.vsix`) packager for `editors/vscode-archlang`.

Produces a standard OPC / VSIX ZIP archive (`[Content_Types].xml`, `extension.vsixmanifest`,
and `extension/...` files) installable directly via `code --install-extension <file.vsix>`.
"""

from __future__ import annotations

import argparse
import html
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXT_DIR = ROOT / "editors" / "vscode-archlang"

CONTENT_TYPES_XML = """<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension=".json" ContentType="application/json"/>
  <Default Extension=".js" ContentType="application/javascript"/>
  <Default Extension=".ts" ContentType="text/plain"/>
  <Default Extension=".md" ContentType="text/markdown"/>
  <Default Extension=".code-snippets" ContentType="application/json"/>
  <Default Extension=".vsixmanifest" ContentType="text/xml"/>
</Types>
"""


def build_vsix_manifest(pkg: dict) -> str:
    publisher = html.escape(pkg["publisher"])
    name = html.escape(pkg["name"])
    version = html.escape(pkg["version"])
    display = html.escape(pkg.get("displayName", name))
    desc = html.escape(pkg.get("description", ""))
    cats = html.escape(",".join(pkg.get("categories", ["Programming Languages"])))
    engine = html.escape(pkg.get("engines", {}).get("vscode", "^1.85.0"))
    return f"""<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011" xmlns:d="http://schemas.microsoft.com/developer/vsx-schema-design/2011">
  <Metadata>
    <Identity Language="en-US" Id="{name}" Version="{version}" Publisher="{publisher}"/>
    <DisplayName>{display}</DisplayName>
    <Description xml:space="preserve">{desc}</Description>
    <Categories>{cats}</Categories>
    <Properties>
      <Property Id="Microsoft.VisualStudio.Code.Engine" Value="{engine}"/>
      <Property Id="Microsoft.VisualStudio.Code.ExtensionDependencies" Value=""/>
      <Property Id="Microsoft.VisualStudio.Code.ExtensionPack" Value=""/>
    </Properties>
  </Metadata>
  <Installation>
    <InstallationTarget Id="Microsoft.VisualStudio.Code"/>
  </Installation>
  <Dependencies/>
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Content.Details" Path="extension/README.md" Addressable="true"/>
  </Assets>
</PackageManifest>
"""


def package_vsix(out_path: Path | None = None) -> Path:
    pkg = json.loads((EXT_DIR / "package.json").read_text(encoding="utf-8"))
    target = out_path or (ROOT / "dist" / f"{pkg['name']}-{pkg['version']}.vsix")
    target.parent.mkdir(parents=True, exist_ok=True)

    fixed_dt = (2026, 1, 1, 0, 0, 0)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, content in (
            ("[Content_Types].xml", CONTENT_TYPES_XML),
            ("extension.vsixmanifest", build_vsix_manifest(pkg)),
        ):
            zi = zipfile.ZipInfo(arcname, date_time=fixed_dt)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            zf.writestr(zi, content.encode("utf-8"))

        for fp in sorted(EXT_DIR.rglob("*")):
            if fp.is_file():
                rel = fp.relative_to(EXT_DIR).as_posix()
                zi = zipfile.ZipInfo(f"extension/{rel}", date_time=fixed_dt)
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.external_attr = 0o644 << 16
                zf.writestr(zi, fp.read_bytes())

    return target


def main() -> int:
    ap = argparse.ArgumentParser(description="Package ArchLang VS Code extension into a .vsix archive")
    ap.add_argument("-o", "--out", default=None)
    args = ap.parse_args()
    out = package_vsix(Path(args.out) if args.out else None)
    print(f"Packaged VS Code extension -> {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
