"""Hash deployable files by path and contents."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path


def site_digest(root: Path) -> str:
    if not (root / "index.html").is_file():
        raise ValueError("Missing site index.html")

    hasher = hashlib.sha256()
    total_bytes = 0
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if path.is_symlink() or any(part.startswith(".") for part in relative.parts):
            raise ValueError(f"Unexpected Pages path {relative}")
        if path.is_dir():
            continue
        if not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError(f"Unexpected Pages file type at {relative}")
        content = path.read_bytes()
        total_bytes += len(content)
        hasher.update(relative.as_posix().encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(hashlib.sha256(content).digest())

    if total_bytes >= 1_000_000_000:
        raise ValueError("Pages artifact exceeds its one-gigabyte published site limit")
    return hasher.hexdigest()


if __name__ == "__main__":
    print(site_digest(Path(sys.argv[1])))
