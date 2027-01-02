# ArchLang for VS Code (`archlang-vscode`)

Official Visual Studio Code extension for **ArchLang v1.0** — deterministic Architecture-as-Code.

## Features

- **Syntax Highlighting & Snippets** for `.arch` files (`grid`, `module`, `use`, `clone`, `repeat`, all 25 multi-discipline entities, and 19 dimensional units).
- **Live Language Server (`arch lsp`)**:
  - Real-time syntax, dimensional type, geometry, and **2.5D/3D spatial clash squiggles**.
  - **1-Click Clash Quick Fixes** powered by feasible offset intervals and Compact Patch (`<= 40` tokens).
  - **Rich Hover** for `@grid.B2` resolved coordinates, `let` constants, property types/enums, and entity schemas.
  - **Go-to-Definition** (`F12`) & **Document Symbol Outline**.
  - **Lossless Canonical Formatting** (`Shift+Alt+F`).
- **Embedded ArchStudio Webview Preview** (`ArchLang: Open ArchStudio Interactive Preview`): launches the offline WebAssembly + 3D Solid Section-Box workspace right inside VS Code.

## Installation

Package and install from the repository root:

```bash
python3 scripts/package_vsix.py
code --install-extension dist/archlang-vscode-1.0.0.vsix
```
