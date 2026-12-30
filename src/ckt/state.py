"""What ckt remembers between runs: a record of each built tree, locks and logs."""

import fcntl
import hashlib
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from enum import StrEnum
from pathlib import Path

from git_ckt.errors import CktError


class Outcome(StrEnum):
    BUILDING = "building"
    BUILT = "built"
    COMPILED = "compiled"
    """Compiled without ever building packages."""
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    """Recorded as building, but no longer running."""


@dataclass
class Build:
    """The latest build of a tree, and the files of all its builds."""

    tree: str
    source: str
    version: str
    series: str
    output: str
    outcome: Outcome = Outcome.BUILDING
    files: dict[str, list[str]] = field(default_factory=dict)
    """Names of the files written to each output directory, also by earlier builds."""

    def save(self) -> None:
        path = _record_path(Path(self.tree))
        temporary = path.with_suffix(".tmp")
        try:
            temporary.write_text(json.dumps(asdict(self), indent=2) + "\n")
            temporary.replace(path)
        except OSError as e:
            raise CktError(f"cannot write to {path}: {e}") from e

    def add_files(self, *names: str, directory: str | None = None) -> None:
        """Record files in the output directory, or in another one."""
        files = self.files.setdefault(directory or self.output, [])
        files += [name for name in names if name not in files]

    def current_outcome(self) -> Outcome:
        if is_locked(tree_lock(Path(self.tree))):
            return Outcome.BUILDING
        if self.outcome == Outcome.BUILDING:
            return Outcome.INTERRUPTED
        return Outcome(self.outcome)


def directory(name: str = "") -> Path:
    """Return a directory for state, creating it if needed."""
    root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    path = root / "ckt" / name
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise CktError(f"cannot create {path}: {e}") from e
    return path


def tree_id(tree: Path) -> str:
    """Return a name for a tree that is unique and safe to use in paths."""
    return hashlib.sha256(os.fsencode(tree)).hexdigest()[:12]


def find_build(tree: Path) -> Build | None:
    path = _record_path(tree)
    return _load(path) if path.exists() else None


def all_builds() -> list[Build]:
    return sorted(map(_load, directory("builds").glob("*.json")), key=lambda b: b.tree)


def forget_build(tree: Path) -> None:
    _record_path(tree).unlink(missing_ok=True)


def load_steps(series: str, source: str) -> int:
    """Return the number of steps in the last full build of any such tree, or 0."""
    try:
        return int(_steps_path(series, source).read_text())
    except (OSError, ValueError):
        return 0


def save_steps(series: str, source: str, steps: int) -> None:
    path = _steps_path(series, source)
    try:
        path.write_text(f"{steps}\n")
    except OSError as e:
        raise CktError(f"cannot write to {path}: {e}") from e


def tree_lock(tree: Path) -> str:
    return f"tree-{tree_id(tree)}"


@contextmanager
def lock(name: str, busy: str, *, shared: bool = False) -> Iterator[None]:
    """Hold a lock, or fail with the message if it is taken. It does not outlive ckt."""
    with (directory("locks") / name).open("a") as file:
        try:
            fcntl.flock(file, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise CktError(busy) from e
        yield


def is_locked(name: str) -> bool:
    try:
        with lock(name, ""):
            return False
    except CktError:
        return True


def _record_path(tree: Path) -> Path:
    return directory("builds") / f"{tree_id(tree)}.json"


def _steps_path(series: str, source: str) -> Path:
    return directory("steps") / f"{series}-{source}"


def _load(path: Path) -> Build:
    try:
        values = json.loads(path.read_text())
        # Other versions of ckt may have written more.
        known = {f.name for f in fields(Build)}
        return Build(**{name: value for name, value in values.items() if name in known})
    except (OSError, ValueError, TypeError, AttributeError) as e:
        raise CktError(f"cannot read {path}: {e}") from e
