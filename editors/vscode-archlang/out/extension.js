"use strict";
const vscode = require("vscode");
const cp = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");

/**
 * Zero-dependency JSON-RPC 2.0 stdio LSP client for `arch lsp` + ArchStudio Webview Preview.
 */
class ArchLspBridge {
  constructor(exe, diagCollection, output) {
    this.exe = exe;
    this.diagCollection = diagCollection;
    this.output = output;
    this.proc = null;
    this.nextId = 1;
    this.pending = new Map();
    this.buffer = Buffer.alloc(0);
  }

  start() {
    try {
      this.proc = cp.spawn(this.exe, ["lsp"], { stdio: ["pipe", "pipe", "pipe"] });
    } catch (err) {
      this.output.appendLine(`[ArchLang] Failed to start '${this.exe} lsp': ${err}`);
      return;
    }
    this.proc.stdout.on("data", (chunk) => this._onData(chunk));
    this.proc.stderr.on("data", (chunk) => this.output.append(chunk.toString("utf8")));
    this.proc.on("error", (err) => this.output.appendLine(`[ArchLang LSP error] ${err.message}`));
    this.request("initialize", { processId: process.pid, rootUri: null, capabilities: {} });
  }

  stop() {
    if (this.proc) {
      try {
        this.notify("exit", {});
        this.proc.kill();
      } catch (_) {}
      this.proc = null;
    }
  }

  _send(obj) {
    if (!this.proc || !this.proc.stdin.writable) return;
    const body = Buffer.from(JSON.stringify(obj), "utf8");
    const hdr = Buffer.from(`Content-Length: ${body.length}\r\n\r\n`, "ascii");
    this.proc.stdin.write(Buffer.concat([hdr, body]));
  }

  notify(method, params) {
    this._send({ jsonrpc: "2.0", method, params });
  }

  request(method, params) {
    const id = this.nextId++;
    return new Promise((resolve) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        resolve(null);
      }, 4000);
      this.pending.set(id, (res) => {
        clearTimeout(timer);
        resolve(res);
      });
      this._send({ jsonrpc: "2.0", id, method, params });
    });
  }

  _onData(chunk) {
    this.buffer = Buffer.concat([this.buffer, chunk]);
    while (true) {
      const sep = this.buffer.indexOf("\r\n\r\n");
      if (sep === -1) break;
      const headerStr = this.buffer.slice(0, sep).toString("ascii");
      const m = /Content-Length:\s*(\d+)/i.exec(headerStr);
      if (!m) {
        this.buffer = this.buffer.slice(sep + 4);
        continue;
      }
      const len = parseInt(m[1], 10);
      if (this.buffer.length < sep + 4 + len) break;
      const payloadStr = this.buffer.slice(sep + 4, sep + 4 + len).toString("utf8");
      this.buffer = this.buffer.slice(sep + 4 + len);
      try {
        this._handleMsg(JSON.parse(payloadStr));
      } catch (_) {}
    }
  }

  _handleMsg(msg) {
    if (msg.id !== undefined && this.pending.has(msg.id)) {
      const cb = this.pending.get(msg.id);
      this.pending.delete(msg.id);
      cb(msg.result ?? null);
      return;
    }
    if (msg.method === "textDocument/publishDiagnostics" && msg.params) {
      const uri = vscode.Uri.parse(msg.params.uri);
      const diags = (msg.params.diagnostics || []).map((d) => {
        const r = new vscode.Range(
          d.range.start.line,
          d.range.start.character,
          d.range.end.line,
          d.range.end.character
        );
        const sev =
          d.severity === 1
            ? vscode.DiagnosticSeverity.Error
            : d.severity === 2
            ? vscode.DiagnosticSeverity.Warning
            : vscode.DiagnosticSeverity.Information;
        const vd = new vscode.Diagnostic(r, d.message, sev);
        vd.code = d.code;
        vd.source = d.source || "archlang";
        return vd;
      });
      this.diagCollection.set(uri, diags);
    }
  }
}

let lsp = null;

function toLspRange(r) {
  return new vscode.Range(r.start.line, r.start.character, r.end.line, r.end.character);
}

function activate(context) {
  const output = vscode.window.createOutputChannel("ArchLang");
  const diags = vscode.languages.createDiagnosticCollection("archlang");
  const getExe = () => vscode.workspace.getConfiguration("archlang").get("executable", "arch");

  lsp = new ArchLspBridge(getExe(), diags, output);
  lsp.start();

  const syncDoc = (doc, isOpen) => {
    if (doc.languageId !== "archlang") return;
    if (isOpen) {
      lsp.notify("textDocument/didOpen", {
        textDocument: { uri: doc.uri.toString(), languageId: "archlang", version: doc.version, text: doc.getText() },
      });
    } else {
      lsp.notify("textDocument/didChange", {
        textDocument: { uri: doc.uri.toString(), version: doc.version },
        contentChanges: [{ text: doc.getText() }],
      });
    }
  };

  vscode.workspace.textDocuments.forEach((d) => syncDoc(d, true));
  context.subscriptions.push(
    output,
    diags,
    vscode.workspace.onDidOpenTextDocument((d) => syncDoc(d, true)),
    vscode.workspace.onDidChangeTextDocument((e) => syncDoc(e.document, false)),
    vscode.languages.registerHoverProvider("archlang", {
      async provideHover(doc, pos) {
        const res = await lsp.request("textDocument/hover", {
          textDocument: { uri: doc.uri.toString() },
          position: { line: pos.line, character: pos.character },
        });
        if (!res || !res.contents) return null;
        return new vscode.Hover(new vscode.MarkdownString(res.contents.value || ""));
      },
    }),
    vscode.languages.registerCompletionItemProvider(
      "archlang",
      {
        async provideCompletionItems(doc, pos) {
          const items = await lsp.request("textDocument/completion", {
            textDocument: { uri: doc.uri.toString() },
            position: { line: pos.line, character: pos.character },
          });
          return (items || []).map((it) => {
            const ci = new vscode.CompletionItem(it.label);
            ci.detail = it.detail;
            return ci;
          });
        },
      },
      "@",
      ":",
      "."
    ),
    vscode.languages.registerDefinitionProvider("archlang", {
      async provideDefinition(doc, pos) {
        const res = await lsp.request("textDocument/definition", {
          textDocument: { uri: doc.uri.toString() },
          position: { line: pos.line, character: pos.character },
        });
        if (!res || !res.range) return null;
        return new vscode.Location(vscode.Uri.parse(res.uri || doc.uri.toString()), toLspRange(res.range));
      },
    }),
    vscode.languages.registerDocumentSymbolProvider("archlang", {
      async provideDocumentSymbols(doc) {
        const res = await lsp.request("textDocument/documentSymbol", {
          textDocument: { uri: doc.uri.toString() },
        });
        const mapSym = (s) => {
          const ds = new vscode.DocumentSymbol(
            s.name,
            "",
            vscode.SymbolKind.Struct,
            toLspRange(s.range),
            toLspRange(s.selectionRange || s.range)
          );
          ds.children = (s.children || []).map(mapSym);
          return ds;
        };
        return (res || []).map(mapSym);
      },
    }),
    vscode.languages.registerCodeActionsProvider("archlang", {
      async provideCodeActions(doc) {
        const res = await lsp.request("textDocument/codeAction", {
          textDocument: { uri: doc.uri.toString() },
        });
        return (res || []).map((act) => {
          const ca = new vscode.CodeAction(act.title, vscode.CodeActionKind.QuickFix);
          if (act.edit && act.edit.changes) {
            const we = new vscode.WorkspaceEdit();
            for (const [u, edits] of Object.entries(act.edit.changes)) {
              for (const ed of edits) {
                we.replace(vscode.Uri.parse(u), toLspRange(ed.range), ed.newText);
              }
            }
            ca.edit = we;
          }
          return ca;
        });
      },
    }),
    vscode.languages.registerDocumentFormattingEditProvider("archlang", {
      async provideDocumentFormattingEdits(doc) {
        const res = await lsp.request("textDocument/formatting", {
          textDocument: { uri: doc.uri.toString() },
        });
        return (res || []).map((ed) => vscode.TextEdit.replace(toLspRange(ed.range), ed.newText));
      },
    }),
    vscode.commands.registerCommand("archlang.openStudioPreview", () => {
      const editor = vscode.window.activeTextEditor;
      if (!editor) return;
      const archPath = editor.document.fileName;
      const tmpHtml = path.join(os.tmpdir(), `archstudio_${Date.now()}.html`);
      cp.execFile(getExe(), ["studio", archPath, "--out", tmpHtml], (err, _stdout, stderr) => {
        if (err) {
          vscode.window.showErrorMessage(`ArchStudio build failed: ${stderr || err.message}`);
          return;
        }
        const panel = vscode.window.createWebviewPanel(
          "archStudioPreview",
          `ArchStudio — ${path.basename(archPath)}`,
          vscode.ViewColumn.Beside,
          { enableScripts: true }
        );
        panel.webview.html = fs.readFileSync(tmpHtml, "utf8");
        try { fs.unlinkSync(tmpHtml); } catch (_) {}
      });
    }),
    vscode.commands.registerCommand("archlang.autoFixClashes", () => {
      const editor = vscode.window.activeTextEditor;
      if (!editor) return;
      editor.document.save().then(() => {
        cp.execFile(getExe(), ["patch", "autofix", editor.document.fileName, "--write"], (err, stdout, stderr) => {
          if (err) {
            vscode.window.showErrorMessage(`Auto-Fix failed: ${stderr || err.message}`);
          } else {
            output.appendLine(stdout);
            vscode.window.showInformationMessage("ArchLang Auto-Fix Clashes completed.");
          }
        });
      });
    }),
    vscode.commands.registerCommand("archlang.runEngineeringChecks", () => {
      const editor = vscode.window.activeTextEditor;
      if (!editor) return;
      output.show(true);
      const fp = editor.document.fileName;
      for (const subcmd of ["egress", "fea", "climate"]) {
        cp.execFile(getExe(), [subcmd, fp], (_err, stdout, stderr) => {
          output.appendLine(`=== arch ${subcmd} ===\n${stdout || stderr}`);
        });
      }
    })
  );
}

function deactivate() {
  if (lsp) lsp.stop();
}

module.exports = { activate, deactivate };
