from __future__ import annotations

import os
import stat
from pathlib import Path, PureWindowsPath

INTERNAL_DIR = ".sora"
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


class WorkspacePathError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _is_reparse_point(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(attributes & _REPARSE_POINT)


def _check_components(root: Path, relative_parts: tuple[str, ...]) -> None:
    current = root
    for part in relative_parts:
        current = current / part
        if os.path.lexists(current) and _is_reparse_point(current):
            raise WorkspacePathError(
                "PATH_REPARSE_POINT",
                "Symbolic links and junctions are not allowed inside the workspace.",
            )


def resolve_inside_workspace(root: Path, raw: str) -> Path:
    """Resolve a workspace-relative path safely.

    Rejects absolute paths, drive/UNC/device syntax, parent traversal,
    wildcards and reparse points. The returned path is resolved and guaranteed
    to be the workspace root or a descendant of it.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise WorkspacePathError("PATH_INVALID", "Path must be a non-empty string.")
    if "\x00" in raw:
        raise WorkspacePathError("PATH_INVALID", "Path contains a NUL character.")
    text = raw.strip().replace("\\", "/")
    if text.startswith("/") or text.startswith("//"):
        raise WorkspacePathError(
            "PATH_ABSOLUTE", "Absolute, UNC and device paths are not allowed."
        )
    if ":" in text:
        raise WorkspacePathError(
            "PATH_DRIVE", "Drive-qualified and device paths are not allowed."
        )
    if any(char in text for char in "*?"):
        raise WorkspacePathError("PATH_WILDCARD", "Wildcards are not allowed in paths.")

    parts = [part for part in text.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise WorkspacePathError("PATH_TRAVERSAL", "Parent traversal is not allowed.")

    if os.name == "nt":
        is_reserved = getattr(os.path, "isreserved", None)
        if any(
            part.endswith((".", " "))
            or (is_reserved(part) if is_reserved is not None else PureWindowsPath(part).is_reserved())
            for part in parts
        ):
            raise WorkspacePathError("PATH_RESERVED", "Reserved Windows names are not workspace paths.")

    root_resolved = Path(root).resolve()
    _check_components(root_resolved, tuple(parts))
    target = (root_resolved.joinpath(*parts) if parts else root_resolved).resolve()
    try:
        common = Path(os.path.commonpath([str(root_resolved), str(target)]))
    except ValueError as exc:
        raise WorkspacePathError(
            "PATH_OUTSIDE_WORKSPACE", "Path escapes the workspace."
        ) from exc
    if os.path.normcase(str(common)) != os.path.normcase(str(root_resolved)):
        raise WorkspacePathError("PATH_OUTSIDE_WORKSPACE", "Path escapes the workspace.")
    return target


def relative_display(root: Path, target: Path) -> str:
    root_resolved = Path(root).resolve()
    try:
        relative = target.resolve().relative_to(root_resolved)
    except ValueError:
        return str(target)
    return "." if str(relative) == "." else relative.as_posix()


def is_internal_path(root: Path, target: Path) -> bool:
    root_resolved = Path(root).resolve()
    try:
        relative = target.resolve().relative_to(root_resolved)
    except ValueError:
        return True
    return bool(relative.parts) and relative.parts[0] == INTERNAL_DIR
