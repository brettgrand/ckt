"""A status line for long commands, which is overwritten and leaves nothing behind."""

import re
import shutil
import sys
import threading
import time
from pathlib import Path
from types import TracebackType

# What the kernel build prints for each file, e.g. "  CC [M]  fs/ext4/super.o".
_STEP = re.compile(r"^  ([A-Z][A-Z0-9_]*)( \[M\]| [A-Z]{1,2})? +\S")

# How long steps take compared with compiling a file. From the times of two full builds
# of linux in resolute: 75% for compiling, 17% for finishing the modules, and 8% for
# installing and packaging them.
_FINISH_MODULE = 0.3
_INSTALL = 0.05
_PACKAGE = 100

BAR_WIDTH = 20
INTERVAL = 0.2


_allowed = False


def allow(allowed: bool) -> None:
    """Set whether to show status lines at all. They are off by default."""
    global _allowed
    _allowed = allowed


def count_steps(log: Path, targets: list[str]) -> int:
    """Return the number of steps in the log of a full build, or 0 if it is not one.

    The targets are those of a full build.
    """
    try:
        with log.open(encoding="utf-8", errors="replace") as file:
            lines = file.readlines()
    except OSError:
        return 0
    # Both are needed: a clean start, and the default targets.
    commands = {
        line.rstrip().replace("$ fakeroot ", "$ ") for line in lines if line.startswith("$")
    }
    if not commands >= {"$ debian/rules clean", f"$ debian/rules {' '.join(targets)}"}:
        return 0
    return round(sum(map(weigh, lines)))


def weigh(line: str) -> float:
    """Return how much of a build a line of its output stands for, 1 being a compiled file."""
    if line.startswith("dpkg-deb: building package"):
        return _PACKAGE
    step = _STEP.match(line)
    if not step:
        return 0
    if step[1] in ("INSTALL", "STRIP", "SIGN", "ZSTD"):
        return _INSTALL
    if step[1] == "BTF" or line.rstrip().endswith((".mod.o", ".ko")):
        return _FINISH_MODULE
    return 1


class Steps:
    """Counts the steps of a kernel build, by weight."""

    def __init__(self, total: int = 0) -> None:
        self.total = total
        """As many as last time, or 0 if unknown."""
        self.done = 0.0

    def summary(self) -> str:
        if not self.total:
            return f"{int(self.done)} steps"
        # The number differs a little between builds, so do not claim to be finished.
        fraction = min(self.done / self.total, 0.99)
        bar = "#" * int(fraction * BAR_WIDTH)
        return f"[{bar:-<{BAR_WIDTH}}] {fraction:4.0%}"


class StatusLine:
    """Shows the time taken, the steps, and the latest line of output.

    Only on a terminal, and if allowed.
    """

    def __init__(self, steps: Steps | None, *, enabled: bool) -> None:
        self._steps = steps
        self._enabled = enabled and _allowed and sys.stderr.isatty()
        self._line = ""
        self._start = time.monotonic()
        self._stop = threading.Event()
        # Commands can be silent for minutes, so do not wait for output to update the time.
        self._thread = threading.Thread(target=self._run, daemon=True)

    def update(self, line: str) -> None:
        if self._steps:
            self._steps.done += weigh(line)
        if line.strip():
            self._line = line

    def text(self, width: int) -> str:
        seconds = int(time.monotonic() - self._start)
        parts = [f"{seconds // 60}:{seconds % 60:02}"]
        if self._steps:
            parts.append(self._steps.summary())
        # Control characters could move the cursor.
        parts.append(re.sub(r"[^\x20-\x7e]+|\s+", " ", self._line).strip())
        return "  ".join(parts)[: width - 1]

    def __enter__(self) -> "StatusLine":
        if self._enabled:
            self._thread.start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._stop.set()
        if self._enabled:
            self._thread.join()

    def _run(self) -> None:
        shown = False
        while not self._stop.wait(INTERVAL):
            shown = True
            print(
                f"\r{self.text(shutil.get_terminal_size().columns)}\x1b[K", end="", file=sys.stderr
            )
            sys.stderr.flush()
        if shown:
            print("\r\x1b[K", end="", file=sys.stderr, flush=True)
