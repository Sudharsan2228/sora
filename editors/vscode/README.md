# SORA Editor

This local extension lets SORA verify the active VS Code document, write a Python draft, edit it, and open the saved copy. Keep the intended VS Code window in the foreground when giving a voice command. The extension does not use the clipboard or send keystrokes.

To build the extension from this directory:

```powershell
npx @vscode/vsce package --no-dependencies --allow-missing-repository --out ../../dist/sora-editor.vsix
code --install-extension ../../dist/sora-editor.vsix
```

Reload any already-open VS Code windows after installing. The bridge can open drafts in Restricted Mode; running a document inside an untrusted VS Code workspace is blocked.

Try **Write a Python calculator**, **Add user input**, **Save it as calculator.py**, and **Explain how it works**. A named save creates a new file inside SORA's configured workspace; it will not overwrite an existing file. For scripts that call `input()`, give the input explicitly, for example **Run it with input 10**. Review the run request in SORA before it executes.
