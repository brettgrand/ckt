"""Reuse the output of an earlier build in a tree."""

import re
from pathlib import Path, PurePosixPath

from git_ckt import output
from git_ckt.errors import CktError

from ckt.tree import KernelTree

# Stages of debian/rules that need not run again after a change to the kernel. The
# others are the build and the installation of each flavour, and the common headers.
KEPT_STAMPS = ["stamp-build-perarch", "stamp-install-arch-headers"]

# Files that make can build on their own.
OBJECT_SUFFIXES = {".o", ".ko", ".i", ".s", ".ll", ".lst", ".rsi"}
SOURCE_SUFFIXES = {".c", ".S", ".rs"}


def can_reuse(tree: KernelTree) -> bool:
    """Return whether a tree has build output to continue from.

    Fails if that is of another version, rather than have the caller delete it.
    """
    debian = tree.path / "debian"
    if not (debian / "control").is_file() or not any(debian.glob("stamps/stamp-prepare-*")):
        return False
    # A copy that debian/rules makes when cleaning.
    changelog = debian / "changelog"
    text = changelog.read_text(errors="replace") if changelog.is_file() else ""
    match = re.match(r"\S+ \((\S+)\)", text)
    if match and match[1] != tree.version:
        raise CktError(
            f"cannot reuse the build output in {tree.path}: it is of version {match[1]}, "
            f"and the tree is {tree.version} now. "
            "Do a full build, without --incremental or --compile."
        )
    return True


def refresh_config(tree: KernelTree) -> None:
    """Have the kernel configured again if its annotations changed."""
    changed = [
        path.stat().st_mtime for path in tree.path.glob("debian.*/config/**/*") if path.is_file()
    ]
    for stamp in tree.path.glob("debian/stamps/stamp-prepare-*"):
        if (
            stamp.name != "stamp-prepare-perarch"
            and max(changed, default=0) > stamp.stat().st_mtime
        ):
            output.info("The configuration changed, updating it.")
            stamp.unlink()


def discard_flavours(tree: KernelTree) -> None:
    """Have the kernel built, installed and packaged again. Compiled files are kept."""
    for pattern in ("stamp-build-*", "stamp-install-*"):
        for stamp in (tree.path / "debian/stamps").glob(pattern):
            if stamp.name not in KEPT_STAMPS:
                stamp.unlink()


def make_goal(tree: Path, name: str) -> str:
    """Turn the path of a file or directory in the tree into what make calls it."""
    path = PurePosixPath(name)
    if str(path) == ".":
        return "."
    if path.is_absolute() or ".." in path.parts or re.search(r"[^\w./+,@-]", name):
        raise CktError(f'cannot compile "{name}": not a path relative to the kernel tree')
    if (tree / path).is_dir():
        return f"{path}/"
    if path.suffix in SOURCE_SUFFIXES and (tree / path).is_file():
        return str(path.with_suffix(".o"))
    if path.suffix in OBJECT_SUFFIXES and (tree / path.parent).is_dir():
        return str(path)
    raise CktError(f'cannot compile "{name}": no such source file or directory in {tree}')
