"""Delete what builds leave behind."""

import re
import shutil
from pathlib import Path

from git_ckt import git, output
from git_ckt.errors import CktError

from ckt import state

# What a build creates below "debian", as in the clean target of debian/rules.
BUILD_FILES = [
    "build",
    "stamps",
    "tmp-headers",
    "linux-*/",
    ".debhelper",
    "*.debhelper.log",
    "*.substvars",
    "files",
    ".LOCK",
    "control",
    "changelog",
    "canonical-certs.pem",
    "canonical-revoked-certs.pem",
    "scripts/fix-filenames",
]


def clean(tree: Path) -> None:
    """Delete the build output in a tree, and the packages and logs built from it."""
    busy = f"cannot clean {tree}: a build is running"
    with state.lock(state.tree_lock(tree), busy):
        if tree.is_dir():
            paths = build_files(tree)
            for path in paths:
                output.verbose(f"Deleting {path}.")
                _delete(path)
            output.info(f"Cleaned {tree}." if paths else f"Nothing to clean in {tree}.")
        build = state.find_build(tree)
        if build:
            for directory, names in build.files.items():
                _delete_output(Path(directory), names, tree)
            state.forget_build(tree)


def build_files(tree: Path) -> list[Path]:
    """Return the build output in a tree, leaving out anything that is tracked by git."""
    debian = tree / "debian"
    control = debian / "control"
    # Packages are put together in directories with their names, such as "bpftool".
    text = control.read_text(errors="replace") if control.is_file() else ""
    packages = [f"{name}/" for name in re.findall(r"^Package: *([a-z0-9.+-]+)", text, re.MULTILINE)]
    found = []
    for pattern in dict.fromkeys([*BUILD_FILES, *packages]):
        for path in sorted(debian.glob(pattern)):
            if pattern.endswith("/") and (path.is_symlink() or not path.is_dir()):
                continue
            if path not in found and not git.run(
                "ls-files", "--", str(path.relative_to(tree)), cwd=tree
            ):
                found.append(path)
    return found


def _delete_output(directory: Path, names: list[str], tree: Path) -> None:
    present = [directory / name for name in names if (directory / name).is_file()]
    for path in present:
        output.verbose(f"Deleting {path}.")
        _delete(path)
    if present:
        output.info(f"Deleted {len(present)} files from {directory}.")
    # The default location was created by ckt, others may not have been.
    default = tree.parent / "debs"
    if directory.parent == default:
        for path in (directory, default):
            try:
                path.rmdir()
            except OSError:
                # Missing already, or there is something else in it.
                break


def _delete(path: Path) -> None:
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    except OSError as e:
        raise CktError(f"cannot delete {path}: {e}") from e
