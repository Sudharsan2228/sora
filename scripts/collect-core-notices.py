"""Collect dependency metadata and license files from the Core build environment."""

from __future__ import annotations

import shutil
import sys
from importlib import metadata
from pathlib import Path


def main(destination: Path) -> None:
    notices = destination / "core-dependency-notices"
    notices.mkdir()
    index = [
        "SORA Core dependency notices",
        "",
        f"Python {sys.version.split()[0]}",
        "The list below includes the entire Core build environment; some packages are build/test tools.",
        "",
    ]
    for python_license in (Path(sys.base_prefix) / "LICENSE.txt", Path(sys.base_prefix) / "LICENSE"):
        if python_license.is_file():
            shutil.copyfile(python_license, notices / "python-LICENSE.txt")
            break
    distributions = sorted(metadata.distributions(), key=lambda item: item.metadata.get("Name", "").casefold())
    for number, distribution in enumerate(distributions, start=1):
        name = distribution.metadata.get("Name", "unnamed")
        license_name = distribution.metadata.get("License-Expression") or distribution.metadata.get("License")
        index.append(f"{number}. {name} {distribution.version} — {(license_name or 'see package metadata').splitlines()[0]}")
        folder = notices / f"package-{number}"
        for entry in distribution.files or []:
            if not any(entry.name.casefold().startswith(prefix) for prefix in (
                "license", "licence", "copying", "notice", "thirdparty",
            )):
                continue
            file = distribution.locate_file(entry)
            if not file.is_file():
                continue
            folder.mkdir(exist_ok=True)
            target = folder / entry.name
            if not target.exists():
                shutil.copyfile(file, target)
        package_metadata = distribution.read_text("METADATA")
        if package_metadata:
            folder.mkdir(exist_ok=True)
            (folder / "METADATA.txt").write_text(package_metadata, encoding="utf-8")
    (notices / "README.txt").write_text("\n".join(index) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
