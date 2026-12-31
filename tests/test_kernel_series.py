import re
from datetime import UTC, datetime

import pytest
import yaml

from ckt.highlight import highlight
from ckt.kernel_series import extract, shorten_blackouts

AWS = """\
linux-aws:
  owner: someone     # for now
#  stakeholder: nobody
  packages:

    linux-aws:
      repo: ['git://example.com/aws', 'master-next']
  blackout: ['2026-12-23']
  # the end of aws
"""

RESOLUTE = f"""\
'26.04':
  codename: resolute
  supported: true  # until 2031
  routing-map:
    default: stable
  sources:
    linux:
      supported: true

{"".join(f"    {line}" if line.strip() else line for line in AWS.splitlines(keepends=True))}"""

CONTENT = f"""\
# About this file
defaults:
  blackout: &dates ['2026-12-23']

# 26.04 (Resolute Racoon)
{RESOLUTE.replace("['2026-12-23']", "*dates")}
# 5.10 (breezy)
'5.10':
  codename: breezy
"""


SUMMARY = """\
'26.04':
  codename: resolute
  supported: true  # until 2031
  routing-map:
    default: stable
  sources:
    - linux
    - linux-aws
"""


@pytest.fixture
def show(ckt, tmp_path):
    path = tmp_path / "kernel-series.yaml"
    path.write_text(CONTENT)
    return lambda *args: ckt("kernel", "series", *args, "--series-file", str(path))


def test_all_series(show):
    assert show() == (0, f"{SUMMARY}\n'5.10':\n  codename: breezy\n", "")


@pytest.mark.parametrize("name", ["resolute", "26.04"])
def test_series(show, name):
    assert show(name) == (0, SUMMARY, "")


def test_last_series(show):
    assert show("breezy") == (0, "'5.10':\n  codename: breezy\n", "")


@pytest.mark.parametrize("name", ["aws", "linux-aws"])
def test_kernel(show, name):
    assert show("resolute", name) == (0, AWS, "")


def test_kernel_before_another(show):
    assert show("resolute", "linux") == (0, "linux:\n  supported: true\n", "")


def test_current_directory(show, tmp_path, monkeypatch):
    directory = tmp_path / "resolute"
    directory.mkdir()
    monkeypatch.chdir(directory)
    assert show(".", "aws") == (0, AWS, "")
    assert show(".") == (0, SUMMARY, "")


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["defaults"], 'cannot find series "defaults"'),
        (["resolute", "gcp"], 'cannot find kernel "gcp" in resolute'),
        (["breezy", "aws"], 'cannot find kernel "aws" in breezy'),
        (["."], 'cannot use "." as the series'),
    ],
)
def test_not_found(show, tmp_path, monkeypatch, args, message):
    monkeypatch.chdir(tmp_path)
    code, out, err = show(*args)
    assert (code, out) == (1, "")
    assert message in err


@pytest.mark.parametrize("content", ["a: [", "- a"])
def test_bad_file(ckt, tmp_path, content):
    path = tmp_path / "bad.yaml"
    path.write_text(content)
    code, _, err = ckt("kernel", "series", "resolute", "--series-file", str(path))
    assert code == 1
    assert f"cannot parse {path}" in err


def test_missing_file(ckt, tmp_path):
    code, _, err = ckt("kernel", "series", "--series-file", str(tmp_path / "none"))
    assert code == 1
    assert "cannot read" in err


SHARED = """\
defaults:
  dates: &dates
    - ['2026-12-23']  # holidays
    # the end of the dates
  route: &route
    build: &ppa ppa:team/build
    blackout: *dates
  owner: &owner someone

'26.04':
  codename: resolute
  sources:
    linux:
      owner: *owner
      swm:
        blackout: *dates  # sorry
      routes:
        - *route
        - [*ppa, *owner]
"""


def test_aliases():
    assert (
        extract(SHARED, "resolute", "linux")
        == """\
linux:
  owner: someone
  swm:
    blackout:  # sorry  # from *dates
      - ['2026-12-23']  # holidays
      # the end of the dates
  routes:
    -  # from *route
      build: &ppa ppa:team/build
      blackout:  # from *dates
        - ['2026-12-23']  # holidays
        # the end of the dates
    - [ppa:team/build, someone]
"""
    )
    expected = yaml.safe_load(SHARED)["26.04"]["sources"]
    assert yaml.safe_load(extract(SHARED, "resolute", "linux")) == expected


def test_highlight():
    text = "a: &x 'é # 1'  # why\nb: [true, git://host/x, *x]\n"
    colored = highlight(text)
    assert re.sub(r"\x1b\[[0-9;]*m", "", colored) == text
    assert "\x1b[90m# why\x1b[0m" in colored
    assert "\x1b[32m'é # 1'\x1b[0m" in colored
    assert "\x1b[33mtrue\x1b[0m" in colored
    assert "\x1b[34m\x1b[4mgit://host/x\x1b[0m" in colored
    assert "\x1b[35m*x\x1b[0m" in colored


@pytest.mark.parametrize(
    ("now", "shown"),
    [
        ((2026, 1, 1), "first"),
        ((2026, 3, 5), "first"),
        ((2026, 4, 1), "second"),
        ((2026, 9, 5), "third"),
        ((2027, 1, 1), "third"),
    ],
)
def test_shorten_blackouts(now, shown):
    # Not in order, as in the real file.
    text = """\
linux:
  swm:
    deployment-blackout:  # from *dates
      - ['2026-03-01 16:00', '2026-03-09 16:00']  # first
      - ['2026-09-01 16:00', '2026-09-09 16:00']  # third
      - ['2026-06-01 16:00', '2026-06-09 16:00']  # second
  owner: someone
"""
    lines = shorten_blackouts(text, datetime(*now, tzinfo=UTC)).splitlines()
    assert lines[:3] + lines[4:] == [*text.splitlines()[:3], "  owner: someone"]
    assert lines[3].endswith(f"# {shown}")


def test_unknown_blackout_dates(capfd):
    text = "deployment-blackout:\n  - ['Easter', 'May']\n  - ['June', 'July']\n"
    assert shorten_blackouts(text) == text
    assert "cannot read the dates" in capfd.readouterr().err
