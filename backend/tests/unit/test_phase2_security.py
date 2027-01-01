from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from sora.engines.security.policy import SecurityEngine
from sora.engines.security.redaction import (
    REDACTED,
    canonical_json,
    hash_value,
    redact_value,
    truncate_text,
)
from sora.engines.skills.manifest import ExpectedOutcome, SkillManifest
from sora.engines.skills.workspace import (
    WorkspacePathError,
    is_internal_path,
    resolve_inside_workspace,
)


def _manifest(capabilities: list[str]) -> SkillManifest:
    return SkillManifest(
        slug="test.skill",
        version="1.0.0",
        name="Test skill",
        description="Test skill for policy tests.",
        capabilities=capabilities,
        input_schema={"type": "object", "properties": {"path": {"type": "string"}}},
        output_schema={"type": "object"},
        supported_outcomes=["path_exists"],
        timeout_seconds=30,
        handler="test.handler",
    )


def test_workspace_rejects_escape_forms(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    valid = resolve_inside_workspace(workspace, "notes/todo.txt")
    assert valid == (workspace / "notes" / "todo.txt").resolve()
    assert resolve_inside_workspace(workspace, ".") == workspace.resolve()

    bad = [
        "",
        "   ",
        "../outside.txt",
        "notes/../../outside.txt",
        "/etc/passwd",
        "\\\\server\\share\\file.txt",
        "//server/share/file.txt",
        "C:\\Windows\\system.ini",
        "C:relative.txt",
        "notes/*.txt",
        "notes/file?.txt",
        "notes/\x00evil.txt",
    ]
    for raw in bad:
        with pytest.raises(WorkspacePathError) as exc_info:
            resolve_inside_workspace(workspace, raw)
        assert exc_info.value.code.startswith("PATH_"), raw

    inside = resolve_inside_workspace(workspace, ".sora/backups/x")
    assert is_internal_path(workspace, inside) is True
    assert is_internal_path(workspace, valid) is False
    assert is_internal_path(workspace, tmp_path / "elsewhere") is True


def test_workspace_rejects_reparse_points(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = workspace / "linked"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not permitted on this machine")
    with pytest.raises(WorkspacePathError) as exc_info:
        resolve_inside_workspace(workspace, "linked/file.txt")
    assert exc_info.value.code == "PATH_REPARSE_POINT"


def test_policy_allows_only_enabled_workspace_capabilities(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    engine = SecurityEngine(workspace)

    read = engine.evaluate(_manifest(["fs.read"]), {"path": "a.txt"})
    assert read.outcome == "allow"
    assert read.risk == "R0"

    write = engine.evaluate(
        _manifest(["fs.write"]),
        {"path": "a.txt"},
        expected_outcome=ExpectedOutcome(type="path_exists", path="a.txt"),
    )
    assert write.outcome == "allow"
    assert write.risk == "R1"

    delete = engine.evaluate(
        _manifest(["fs.delete"]),
        {"path": "a.txt"},
        expected_outcome=ExpectedOutcome(type="path_missing", path="a.txt"),
    )
    assert delete.outcome == "approval_required"
    assert delete.risk == "R3"
    assert delete.code == "APPROVAL_REQUIRED"

    for capability, code in (
        ("network.outbound", "CAPABILITY_DENIED"),
        ("system.settings", "CAPABILITY_DENIED"),
        ("desktop.input", "CAPABILITY_DENIED"),
        ("window.control", "CAPABILITY_DENIED"),
        ("credential.access", "CAPABILITY_UNKNOWN"),
        ("totally_made_up", "CAPABILITY_UNKNOWN"),
    ):
        decision = engine.evaluate(_manifest([capability]), {"path": "a.txt"})
        assert decision.outcome == "deny", capability
        assert decision.code == code, capability

    for capability in ("app.launch", "terminal.exec", "process.manage", "screen.capture"):
        decision = engine.evaluate(_manifest([capability]), {})
        assert decision.outcome == "approval_required", capability
        assert decision.risk == "R2"


def test_policy_denies_escaping_paths_and_protected_targets(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    engine = SecurityEngine(workspace)
    write = _manifest(["fs.write"])
    delete = _manifest(["fs.delete"])
    app_launch = _manifest(["app.launch"])
    terminal = _manifest(["terminal.exec"])

    escape = engine.evaluate(write, {"path": "../outside.txt"})
    assert escape.outcome == "deny"
    assert escape.code == "PATH_TRAVERSAL"

    absolute = engine.evaluate(write, {"path": "C:\\Windows\\win.ini"})
    assert absolute.outcome == "deny"
    assert absolute.code == "PATH_DRIVE"

    escape_app_target = engine.evaluate(app_launch, {"workspace_path": "../outside"})
    assert escape_app_target.outcome == "deny"
    assert escape_app_target.code == "PATH_TRAVERSAL"
    internal_terminal_dir = engine.evaluate(
        terminal, {"working_directory": ".sora/backups"}
    )
    assert internal_terminal_dir.outcome == "deny"
    assert internal_terminal_dir.code == "INTERNAL_PATH_PROTECTED"

    for manifest, path, code in (
        (write, ".", "WORKSPACE_ROOT_PROTECTED"),
        (delete, ".", "WORKSPACE_ROOT_PROTECTED"),
        (write, ".sora/backups/x.txt", "INTERNAL_PATH_PROTECTED"),
        (delete, ".sora", "INTERNAL_PATH_PROTECTED"),
    ):
        decision = engine.evaluate(manifest, {"path": path})
        assert decision.outcome == "deny", (path, decision)
        assert decision.code == code, (path, decision)

    traversal = engine.evaluate(write, {"path": ".sora/../.sora/config.json"})
    assert traversal.outcome == "deny"
    assert traversal.code == "PATH_TRAVERSAL"

    # Reading internal config through a skill is still workspace-contained, but
    # the manifest for builtin fs.read_text cannot name internal paths? Reading
    # the root is permitted and internal reads remain inside the R0 boundary.
    read_root = engine.evaluate(_manifest(["fs.read"]), {"path": "."})
    assert read_root.outcome == "allow"

    bad_outcome = engine.evaluate(
        write,
        {"path": "safe.txt"},
        expected_outcome={"type": "path_exists", "path": "../outside.txt"},
    )
    assert bad_outcome.outcome == "deny"
    assert bad_outcome.code == "PATH_TRAVERSAL"

    non_string = engine.evaluate(write, {"path": ["a.txt"]})
    assert non_string.outcome == "deny"
    assert non_string.code == "PATH_INVALID"


def test_redaction_removes_sensitive_fields_and_bearer_tokens() -> None:
    sample = uuid4().hex
    value = {
        "password": sample,
        "nested": {"api_key": sample, "note": "Authorization: Bearer abc.def-123"},
        "list": [{"access_token": "tok"}, "Bearer xyz"],
        "path": "notes.txt",
        "clipboard_text": "private clipboard",
    }
    safe = redact_value(value)
    assert safe["password"] == REDACTED
    assert safe["nested"]["api_key"] == REDACTED
    assert safe["clipboard_text"] == REDACTED
    assert safe["nested"]["note"] == f"Authorization: Bearer {REDACTED}"
    assert safe["list"][0]["access_token"] == REDACTED
    assert safe["list"][1] == f"Bearer {REDACTED}"
    assert safe["path"] == "notes.txt"
    assert value["password"] == sample

    assert hash_value({"b": 1, "a": 2}) == hash_value({"a": 2, "b": 1})
    assert canonical_json({"b": 1, "a": 2}) == '{"a":2,"b":1}'
    assert truncate_text("abcdef", 4) == "abc…"
    assert truncate_text("abc", 4) == "abc"
