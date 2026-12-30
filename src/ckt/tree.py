"""Find Ubuntu kernel trees and read their packaging."""

import re
from dataclasses import dataclass
from pathlib import Path

from git_ckt.errors import CktError, SeriesNotFoundError
from git_ckt.series import MAIN_TYPE, load_series

_CHANGELOG_ENTRY = re.compile(r"^(?P<source>\S+) \((?P<version>\S+)\) (?P<distribution>[^\s;]+)")


@dataclass(frozen=True)
class KernelTree:
    path: Path
    source: str
    version: str
    series: str
    """Codename of the series it is built for."""


def find_codename(series: str, series_file: Path | None = None) -> str:
    """Return the codename of a series. As in git-ckt, "." is the name of the current directory."""
    if series != ".":
        return load_series(series, series_file).codename
    directory = Path.cwd().name
    try:
        return load_series(directory, series_file).codename
    except SeriesNotFoundError as e:
        raise CktError(
            f'cannot use "." as the series: the current directory "{directory}" '
            "is not named after a series"
        ) from e


def find_tree(series: str, kernel: str) -> Path:
    """Return the tree of a kernel cloned with "ckt kernel git clone" below the current directory.

    As in git-ckt, the series "." is the current directory.
    """
    root = Path("." if series == "." else load_series(series).codename)
    names = [kernel] if kernel.startswith("linux") else [f"linux-{kernel}", kernel]
    for name in names:
        path = root / name / MAIN_TYPE
        if path.is_dir():
            return path.resolve()
    raise CktError(f'cannot find kernel "{kernel}": not cloned in {root.resolve()}')


def needs_root(tree: Path) -> bool:
    """Return whether debian/rules has to run as root, or with fakeroot."""
    try:
        rules = (tree / "debian/rules").read_text(errors="replace")
    except OSError as e:
        raise CktError(f"cannot read {tree / 'debian/rules'}: {e}") from e
    return not re.search(r"^export DEB_RULES_REQUIRES_ROOT\s*:?=\s*no\s*$", rules, re.MULTILINE)


def read_tree(path: Path) -> KernelTree:
    """Read the source, version and series from the changelog of a kernel tree."""
    try:
        env = (path / "debian/debian.env").read_text()
        match = re.search(r"^DEBIAN=(\S+)", env, re.MULTILINE)
        if not match:
            raise CktError(f"cannot read {path / 'debian/debian.env'}: DEBIAN is not set")
        changelog = path / match[1] / "changelog"
        with changelog.open(encoding="utf-8", errors="replace") as lines:
            entries = filter(None, map(_CHANGELOG_ENTRY.match, lines))
            first = next(entries, None)
            if first is None:
                raise CktError(f"cannot read {changelog}: no entries")
            # The entry in progress may not name a series yet.
            released = first
            while released and released["distribution"] == "UNRELEASED":
                released = next(entries, None)
    except (FileNotFoundError, NotADirectoryError) as e:
        raise CktError(f"cannot build {path}: not an Ubuntu kernel tree") from e
    except OSError as e:
        raise CktError(f"cannot read {path}: {e}") from e
    if released is None:
        raise CktError(f"cannot find the series of {path}: all entries are UNRELEASED")
    # Drop the pocket, e.g. "noble-proposed".
    series = released["distribution"].split("-")[0]
    return KernelTree(path, first["source"], first["version"], series)
