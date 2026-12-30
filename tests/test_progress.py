import io
import time
from types import SimpleNamespace

import pytest

from ckt import progress
from ckt.progress import StatusLine, Steps, count_steps, weigh


class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture
def terminal(monkeypatch):
    stream = Terminal()
    # pytest replaces sys.stderr itself again before running the test.
    monkeypatch.setattr(progress, "sys", SimpleNamespace(stderr=stream))
    monkeypatch.setattr(progress, "INTERVAL", 0.01)
    progress.allow(True)
    yield stream
    progress.allow(False)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("  CC      fs/ext4/super.o", 1),
        ("  CC [M]  fs/ext4/super.o\n", 1),
        ("  RUSTC L rust/core.o", 1),
        ("  LD [M]  fs/ext4/ext4.o", 1),
        ("  CC [M]  fs/ext4/ext4.mod.o\n", 0.3),
        ("  LD [M]  fs/ext4/ext4.ko", 0.3),
        ("  BTF [M] fs/ext4/ext4.ko", 0.3),
        ("  SIGN    /build/x.ko", 0.05),
        ("dpkg-deb: building package 'linux-perf' in '../linux-perf.deb'.", 100),
        ("make[1]: Entering directory", 0),
        ("Debug: stamp", 0),
        ("", 0),
    ],
)
def test_weigh(line, expected):
    assert weigh(line) == expected


def test_status_line(terminal):
    with StatusLine(Steps(4), enabled=True) as status:
        status.update("  CC      one.o")
        status.update("  CC      two.o")
        status.update("")
        deadline = time.monotonic() + 10
        while "two.o" not in terminal.getvalue() and time.monotonic() < deadline:
            time.sleep(0.01)
    shown = terminal.getvalue()
    assert "0:00  [##########----------]  50%  CC two.o" in shown
    assert shown.endswith("\r\x1b[K")
    assert "\n" not in shown


def test_status_line_fits_and_has_no_control_characters():
    status = StatusLine(Steps(), enabled=False)
    status.update("  CC      \x1b[31m\r" + "x" * 100)
    text = status.text(40)
    assert text.startswith("0:00  1 steps  CC")
    assert len(text) == 39
    assert text.isprintable()


def test_never_complete_before_the_end():
    steps = Steps(1)
    steps.done = 5
    assert "99%" in steps.summary()


def test_nothing_shown_without_terminal(terminal, monkeypatch):
    monkeypatch.setattr(terminal, "isatty", lambda: False)
    with StatusLine(None, enabled=True):
        time.sleep(0.05)
    assert terminal.getvalue() == ""


def test_count_steps(tmp_path):
    log = tmp_path / "build.log"
    steps = "  CC      a.o\nother\n\n  LD      b.o\n"
    assert count_steps(log, ["one", "two"]) == 0
    log.write_text(f"$ make ckt-binary\n{steps}")
    assert count_steps(log, ["one", "two"]) == 0
    log.write_text(f"$ debian/rules clean\n$ debian/rules one\n{steps}")
    assert count_steps(log, ["one", "two"]) == 0
    log.write_text(f"$ debian/rules clean\n$ debian/rules one two\n{steps}")
    assert count_steps(log, ["one", "two"]) == 2
