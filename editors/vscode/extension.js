const vscode = require("vscode");
const http = require("node:http");
const fs = require("node:fs/promises");
const path = require("node:path");
const crypto = require("node:crypto");

const maxText = 64000;
let server;
let registration;

const digest = (text) => crypto.createHash("sha256").update(text, "utf8").digest("hex");

function snapshot(editor, includeText = false) {
    const doc = editor?.document;
    if (!doc || !["file", "untitled"].includes(doc.uri.scheme)) return null;
    const text = doc.getText();
    if (text.length > maxText) throw new Error("The active editor is too large for a SORA edit.");
    const result = {
        uri: doc.uri.toString(),
        path: doc.uri.scheme === "file" ? doc.uri.fsPath : null,
        version: doc.version,
        language: doc.languageId,
        digest: digest(text),
        empty: !text.trim() && !doc.isDirty,
    };
    if (includeText) {
        result.text = text;
        result.diagnostics = vscode.languages.getDiagnostics(doc.uri).slice(0, 20).map((item) => ({
            message: item.message.slice(0, 500), line: item.range.start.line + 1,
        }));
    }
    return result;
}

function checkFocus(required) {
    if (required && !vscode.window.state.focused) throw new Error("Bring the intended VS Code window to the foreground.");
}

function checkDocument(expected, required) {
    checkFocus(required);
    const editor = vscode.window.activeTextEditor;
    const current = snapshot(editor);
    if (!current || current.uri !== expected.uri || current.version !== expected.version ||
        current.digest !== expected.digest) throw new Error("The active document changed. No edit was applied.");
    return editor;
}

function textArgument(value) {
    if (typeof value !== "string" || !value.trim() || value.length > maxText || value.includes("\0")) {
        throw new Error("The generated document is empty or too large.");
    }
    return value;
}

async function operate(request) {
    if (request.operation === "status") {
        return { focused: vscode.window.state.focused };
    }
    const requireFocus = request.requireFocus !== false;
    checkFocus(requireFocus);
    const editor = vscode.window.activeTextEditor;
    if (request.operation === "inspect") {
        return {
            document: snapshot(editor, request.includeText === true),
            trusted: vscode.workspace.isTrusted,
            workspace: vscode.workspace.workspaceFolders?.filter((folder) => folder.uri.scheme === "file")
                .map((folder) => folder.uri.fsPath) ?? [],
        };
    }
    if (request.operation === "insert") {
        const text = textArgument(request.text);
        if (!["python", "javascript", "typescript", "plaintext"].includes(request.language)) {
            throw new Error("That editor language is not supported.");
        }
        let target;
        if (request.expected) {
            target = checkDocument(request.expected, requireFocus);
            if (!snapshot(target).empty || !target.document.isUntitled) {
                throw new Error("The target is no longer an empty untitled editor.");
            }
            const original = target.document;
            await vscode.languages.setTextDocumentLanguage(original, request.language);
            checkFocus(requireFocus);
            target = vscode.window.activeTextEditor;
            if (target?.document.uri.toString() !== request.expected.uri || !snapshot(target).empty) {
                throw new Error("The empty editor changed.");
            }
            await replace(target, text);
        } else {
            // The draft is already populated, so there is no empty tab even if generation fails.
            const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(request.draftPath));
            if (digest(doc.getText()) !== digest(text)) throw new Error("The draft changed before it could be opened.");
            checkFocus(requireFocus);
            target = await vscode.window.showTextDocument(doc, { preview: false });
        }
        return verified(target, text);
    }
    if (request.operation === "replace") {
        const text = textArgument(request.text);
        const target = checkDocument(request.expected, requireFocus);
        await replace(target, text);
        return verified(target, text);
    }
    if (request.operation === "revealSaved") {
        const target = checkDocument(request.expected, requireFocus);
        const uri = vscode.Uri.file(request.path);
        const saved = await vscode.workspace.openTextDocument(uri);
        if (digest(saved.getText()) !== request.expected.digest) throw new Error("The saved file did not match the draft.");
        checkDocument(request.expected, requireFocus);
        if (request.ownedDraft && target.document.isDirty) {
            if (!await target.document.save()) throw new Error("VS Code did not finish saving the old draft.");
            checkFocus(requireFocus);
            const active = snapshot(vscode.window.activeTextEditor);
            if (active?.uri !== request.expected.uri || active.digest !== request.expected.digest) {
                throw new Error("The draft changed while VS Code was saving.");
            }
        }
        const tab = vscode.window.tabGroups.activeTabGroup.activeTab;
        const shown = await vscode.window.showTextDocument(saved, { preview: false });
        // VS Code may ask what to do with a dirty untitled tab. Leave it intact
        // rather than automating that dialog or reverting a possibly changed buffer.
        if (tab && !target.document.isDirty && tab.input instanceof vscode.TabInputText &&
            tab.input.uri.toString() === request.expected.uri && tab.input.uri.toString() !== uri.toString()) {
            await vscode.window.tabGroups.close(tab);
        }
        return snapshot(shown);
    }
    throw new Error("Unknown editor operation.");
}

async function replace(editor, text) {
    const end = editor.document.positionAt(editor.document.getText().length);
    const applied = await editor.edit((edit) => edit.replace(new vscode.Range(new vscode.Position(0, 0), end), text));
    if (!applied) throw new Error("VS Code did not apply the edit.");
}

function verified(editor, text) {
    const current = snapshot(editor);
    if (current.digest !== digest(text)) throw new Error("The editor contents could not be verified.");
    return current;
}

async function activate() {
    const directory = process.env.SORA_EDITOR_BRIDGE_DIR || path.join(process.env.LOCALAPPDATA || "", "SORA", "editor-bridge");
    await fs.mkdir(directory, { recursive: true });
    const token = crypto.randomBytes(32).toString("hex");
    const key = crypto.randomUUID();
    let busy = false;
    server = http.createServer(async (request, response) => {
        response.setHeader("Content-Type", "application/json");
        response.setHeader("Cache-Control", "no-store");
        if (request.method !== "POST" || request.url !== "/v1/editor" || request.headers.origin ||
            request.headers.authorization !== `Bearer ${token}` ||
            request.headers["content-type"] !== "application/json") {
            response.writeHead(403).end("{}");
            return;
        }
        if (busy) {
            response.writeHead(409).end(JSON.stringify({ error: "Another editor operation is in progress." }));
            return;
        }
        busy = true;
        try {
            const chunks = [];
            let size = 0;
            for await (const chunk of request) {
                size += chunk.length;
                if (size > 512000) throw new Error("Editor request is too large.");
                chunks.push(chunk);
            }
            response.end(JSON.stringify(await operate(JSON.parse(Buffer.concat(chunks)))));
        } catch (error) {
            response.writeHead(409).end(JSON.stringify({ error: String(error.message).slice(0, 400) }));
        } finally {
            busy = false;
        }
    });
    server.requestTimeout = 5000;
    await new Promise((resolve, reject) => {
        server.once("error", reject);
        server.listen(0, "127.0.0.1", resolve);
    });
    registration = path.join(directory, `${key}.json`);
    await fs.writeFile(registration, JSON.stringify({ port: server.address().port, token, pid: process.pid }),
        { flag: "wx", mode: 0o600 });
}

async function deactivate() {
    server?.close();
    if (registration) await fs.unlink(registration).catch(() => {});
}

module.exports = { activate, deactivate };
