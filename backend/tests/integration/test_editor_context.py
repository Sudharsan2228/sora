from __future__ import annotations

from pathlib import Path

from fixtures.fake_ollama import json_action
from helpers import run_app
from sora.conversation.editor import EditorWindow, source_digest


class EditorWindowDouble:
    def __init__(self) -> None:
        self.document = None
        self.opens = 0

    async def resolve(self, *, explicit: bool, preferred: str | None) -> EditorWindow:
        assert explicit
        assert preferred in (None, "test-window")
        return EditorWindow("test-window", 8080, "")

    async def invoke(self, _endpoint: EditorWindow, **request):
        operation = request["operation"]
        if operation == "inspect":
            return {
                "document": self.document.copy() if self.document else None,
                "workspace": [],
                "trusted": True,
            }
        if operation == "insert":
            self.opens += 1
            path = request["draftPath"]
            text = Path(path).read_text(encoding="utf-8")
            self.document = {"uri": Path(path).as_uri(), "path": path, "version": 1, "text": text}
        else:
            assert self.document and request["expected"]["digest"] == self.document["digest"]
            if operation == "replace":
                self.document["version"] += 1
                self.document["text"] = request["text"]
            else:
                assert operation == "revealSaved"
                self.document.update(path=request["path"], uri=Path(request["path"]).as_uri())
        self.document.update(digest=source_digest(self.document["text"]), language="python", diagnostics=[], empty=False)
        return {k: v for k, v in self.document.items() if k not in ("text", "diagnostics")}


async def test_editor_followups_use_one_document_then_bind_the_run_to_the_saved_code(make_settings, fake_ollama):
    async with run_app(make_settings()) as harness:
        services = harness.app.state.services
        editor = services.turns.editor
        bridge = EditorWindowDouble()
        editor.bridge = bridge
        conversation = (await harness.create_conversation())["id"]
        await editor.context_update(conversation, app="vscode")

        async def send(text):
            accepted = await harness.post_message(conversation, text, text)
            detail = await harness.wait_for_turn(conversation, accepted["turn_id"])
            return detail["messages"][-1]

        fake_ollama.queue(json_action({"source": "def fib(n):\n    return n if n < 2 else fib(n-1) + fib(n-2)\nprint(fib(5))"}))
        await send("Write a Python program to calculate Fibonacci numbers")
        draft_uri = bridge.document["uri"]
        fake_ollama.queue(json_action({"source": "def fib(n):\n    return n if n < 2 else fib(n-1) + fib(n-2)\nprint(fib(int(input())))"}))
        await send("Add user input")
        assert bridge.document["uri"] == draft_uri and bridge.opens == 1
        assert "input()" in bridge.document["text"]
        assert "Saved fibonacci.py" in (await send("Save it as fibonacci.py"))["content"]
        target = harness.settings.workspace_path / "fibonacci.py"
        assert target.read_text() == bridge.document["text"]
        assert "needs input" in (await send("Run it"))["content"]
        offer = (await send("Run it with input 10"))["delivery"]
        assert offer["task_status"] == "awaiting_approval"
        result = await send("Yes")
        assert result["delivery"]["task_id"] == offer["task_id"]
        assert result["delivery"]["task_status"] == "completed"
        assert "Program output:\n    55" in result["content"]
        fake_ollama.queue(json_action({"explanation": "The function adds the two preceding Fibonacci numbers."}))
        assert "preceding" in (await send("Explain how it works"))["content"]

        # A changed on-disk document may not execute under the earlier approval.
        offer = (await send("Run it with input 11"))["delivery"]
        target.write_text("print('unreviewed')\n")
        result = await send("Yes.")
        assert result["delivery"]["task_id"] == offer["task_id"]
        assert result["delivery"]["task_status"] == "blocked"
        assert "EDITOR_PYTHON_CHANGED" in result["content"]
        assert "unreviewed" not in result["content"]
