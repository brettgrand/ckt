import subprocess

import pytest
import yaml

from ckt.derive import find_parent, suggest_entry

SERIES = """\
'26.04':
  codename: resolute
  sources:
    linux:
      routing: ubuntu/4
      packages:
        linux:
          repo: ['git://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux/+git/resolute', next]
          repo-push: ['git@example.com:ubuntu-kernel/linux--resolute', 'next']
        linux-meta:
          type: meta
          repo: ['git://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux-meta/+git/resolute']
        linux-generate:
          type: generate
      owner: someone
      supported: true
      snaps:
        pc-kernel:
          repo: ['https://git.launchpad.net/snaps', 'pc']
    linux-corp:
      private: true
      packages:
        linux-corp:
          repo: ['git+ssh://git.launchpad.net/~corp/ubuntu/+source/linux-corp/+git/resolute']
        linux-corp-modules:
          type: extra
    linux-empty:
      packages:
        linux-empty:
"""


def git(*args, cwd):
    result = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return result.stdout.strip()


@pytest.fixture
def derive(ckt, tmp_path, monkeypatch):
    """Run ckt kernel derive where git gets the repositories of Launchpad from a directory."""
    server = tmp_path / "server"
    for name, branch in (("linux", "next"), ("linux-meta", "master")):
        path = server / f"~ubuntu-kernel/ubuntu/+source/{name}/+git/resolute"
        path.mkdir(parents=True)
        git("init", "-b", branch, cwd=path)
        author = ("-c", "user.name=a", "-c", "user.email=a@example.com")
        git(*author, "commit", "--allow-empty", "-m", name, cwd=path)
    config = tmp_path / "gitconfig"
    config.write_text(f'[url "{server}/"]\n  insteadOf = git://git.launchpad.net/\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    series_file = tmp_path / "series.yaml"
    series_file.write_text(SERIES)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    return lambda *args: ckt("kernel", "derive", *args, "--series-file", str(series_file))


def test_derive(derive, tmp_path):
    code, out, err = derive("resolute", "linux", "foo")
    assert (code, out) == (0, "resolute/linux-foo/kernel-series.yaml\n"), err
    new = tmp_path / "work/resolute/linux-foo"
    assert sorted(p.name for p in new.iterdir()) == ["kernel-series.yaml", "linux", "meta"]
    expected = [("linux", "linux", "next"), ("meta", "linux-meta", "master")]
    for package_type, subject, branch in expected:
        path = new / package_type
        assert git("log", "--format=%s", cwd=path) == subject
        assert git("branch", "--show-current", cwd=path) == branch
        # Nothing can be pushed to the parent by accident.
        assert git("remote", cwd=path) == "parent"
        assert git("remote", "get-url", "--push", "parent", cwd=path) == "no-push"
        alternates = (path / ".git/objects/info/alternates").read_text()
        assert alternates == f"{new.parent}/linux/{package_type}/.git/objects\n"

    base = "git://git.launchpad.net/~canonical-kernel/ubuntu/+source"
    entry = yaml.safe_load((new / "kernel-series.yaml").read_text())
    tasks = entry["26.04"]["sources"]["linux-foo"].pop("invalid-tasks")
    assert "boot-testing" in tasks
    assert entry == {
        "26.04": {
            "sources": {
                "linux-foo": {
                    "routing": "ubuntu/4",
                    "variants": ["--"],
                    "packages": {
                        "linux-foo": {
                            "repo": [f"{base}/linux-foo/+git/resolute", "next"],
                            "repo-push": [
                                "git@example.com:canonical-kernel/linux-foo--resolute",
                                "next",
                            ],
                        },
                        "linux-meta-foo": {
                            "type": "meta",
                            "repo": [f"{base}/linux-meta-foo/+git/resolute"],
                        },
                        "linux-generate-foo": {"type": "generate"},
                    },
                    "owner": "TODO",
                    "supported": False,
                    "development": True,
                    "backport": False,
                    "derived-from": ["26.04", "linux"],
                }
            }
        }
    }


def test_name_with_prefix_in_series_directory(derive, tmp_path, monkeypatch):
    directory = tmp_path / "work/resolute"
    directory.mkdir()
    monkeypatch.chdir(directory)
    code, out, err = derive(".", "linux", "linux-foo")
    assert (code, out) == (0, "linux-foo/kernel-series.yaml\n"), err
    assert (directory / "linux-foo/meta/.git").exists()


def test_keeps_what_is_there(derive, tmp_path):
    derive("resolute", "linux", "foo")
    new = tmp_path / "work/resolute/linux-foo"
    (new / "kernel-series.yaml").write_text("edited")
    (new / "linux/change").touch()
    subprocess.run(["rm", "-r", new / "meta"], check=True)
    code, _, err = derive("resolute", "linux", "foo")
    assert code == 0
    assert "linux-foo/linux already exists" in err
    assert (new / "kernel-series.yaml").read_text() == "edited"
    assert (new / "linux/change").exists()
    assert (new / "meta/.git").exists()


def test_team_and_names_follow_the_parent():
    text = suggest_entry(find_parent(SERIES, "resolute", "corp", None), "linux-foo")
    entry = yaml.safe_load(text)["26.04"]["sources"]["linux-foo"]
    url = "git+ssh://git.launchpad.net/~corp/ubuntu/+source/linux-foo/+git/resolute"
    assert entry["packages"] == {
        "linux-foo": {"repo": [url]},
        "linux-foo-modules": {"type": "extra"},
    }
    assert entry["private"] is True
    assert "routing" not in entry


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["resolute", "aws", "foo"], 'cannot find kernel "aws" in resolute'),
        (["noble", "linux", "foo"], 'cannot find series "noble"'),
        ([".", "linux", "foo"], 'cannot use "." as the series'),
        (["resolute", "linux", "corp"], "cannot create linux-corp: already a kernel"),
        (["resolute", "linux", "../foo"], 'cannot use "../foo" as a kernel name'),
        (["resolute", "empty", "foo"], "it has no repositories"),
    ],
)
def test_errors_create_nothing(derive, tmp_path, args, message):
    code, out, err = derive(*args)
    assert (code, out) == (1, "")
    assert message in err
    assert list((tmp_path / "work").iterdir()) == []


def test_parent_is_not_a_repository(derive, tmp_path):
    (tmp_path / "work/resolute/linux/meta").mkdir(parents=True)
    code, _, err = derive("resolute", "linux", "foo")
    assert code == 1
    assert "not a full clone" in err
    assert not (tmp_path / "work/resolute/linux-foo").exists()
