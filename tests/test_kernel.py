import json
import os
import stat
import subprocess
from pathlib import Path

import pytest
from git_ckt import git
from git_ckt.errors import CktError

from ckt import incremental, state
from ckt.tree import find_tree, read_tree
from ckt.workspace import MODPOST

# Records its arguments, and plays the part of LXD.
FAKE_LXC = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
state = Path(os.environ["FAKE_LXC"])
with (state / "calls").open("a") as f:
    f.write(json.dumps(args) + "\\n")
command = args[args.index("--") + 1:] if "--" in args else []
if args[0] == "list":
    print((state / "containers").read_text())
elif args[:2] == ["storage", "list"]:
    print((state / "pools").read_text())
elif args[:2] == ["init", "--auto"]:
    (state / "pools").write_text('[{"name": "default"}]')
elif args[:2] == ["image", "info"]:
    sys.exit(args[2] != "ubuntu:resolute")
elif command[:1] == ["find"] and "-delete" not in command:
    print(command[1] + "/linux-image.deb")
elif command[:1] in (["fakeroot"], ["debian/rules"], ["make"], ["apt-get"]):
    print("command output\\n  CC      a.o\\n  LD      b.o")
    sys.exit(2 if (state / "fail").read_text() in command else 0)
elif args[:2] == ["file", "pull"]:
    for path in args[2:-1]:
        (Path(args[-1]) / Path(path).name).touch()
"""


@pytest.fixture
def lxc(tmp_path, monkeypatch):
    """Put a fake lxc on PATH and return its state directory."""
    state = tmp_path / "lxc"
    state.mkdir()
    set_container(state, "Running")
    (state / "pools").write_text('[{"name": "default"}]')
    (state / "fail").write_text("nothing")
    (state / "calls").touch()
    program = state / "bin/lxc"
    program.parent.mkdir()
    program.write_text(FAKE_LXC)
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    (program.parent / "lxd").symlink_to(program)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("PATH", f"{program.parent}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_LXC", str(state))
    return state


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """Create a kernel tree in a series directory and change to the latter."""
    path = tmp_path / "resolute/linux-aws/linux"
    (path / "debian").mkdir(parents=True)
    (path / "debian/debian.env").write_text("DEBIAN=debian.aws\n")
    (path / "debian/rules").write_text("export DEB_RULES_REQUIRES_ROOT := no\n")
    (path / "debian.aws").mkdir()
    write_changelog(path, "linux-aws (7.0.0-1.1) resolute; urgency=medium\n")
    monkeypatch.chdir(tmp_path / "resolute")
    return path


def set_container(state: Path, status: str, ready: bool = True) -> None:
    config = {"user.ckt-ready": "true"} if ready else {}
    container = {"name": "ckt-resolute", "status": status, "config": config}
    (state / "containers").write_text(json.dumps([container]))


def write_changelog(tree: Path, text: str) -> None:
    (tree / "debian.aws/changelog").write_text(text)


def calls(state: Path) -> list[list[str]]:
    return [json.loads(line) for line in (state / "calls").read_text().splitlines()]


def commands(state: Path) -> list[list[str]]:
    """Return the commands run in the container."""
    return [c[c.index("--") + 1 :] for c in calls(state) if c[0] == "exec"]


def test_git_runs_git_ckt(ckt, tmp_path):
    series_file = tmp_path / "series.yaml"
    series_file.write_text("'26.04': {codename: resolute, sources: {linux: {}, linux-aws: {}}}")
    code, out, _ = ckt("kernel", "git", "clone", "resolute", "--series-file", str(series_file))
    assert (code, out) == (0, "linux\nlinux-aws\n")


def test_git_help(ckt):
    code, out, _ = ckt("help", "kernel", "git", "clone")
    assert code == 0
    assert "ckt kernel git clone" in out


def test_build(ckt, lxc, tree):
    code, out, err = ckt("kernel", "build", ".", "aws")
    debs = tree.parent / "debs/linux-aws_7.0.0-1.1"
    assert (code, out) == (0, f"{debs / 'linux-image.deb'}\n"), err
    assert (debs / "linux-image.deb").exists()
    assert "command output" in (debs / "build.log").read_text()
    assert "command output" not in err

    run = [c for c in commands(lxc) if c[0] in ("debian/rules", "apt-get")]
    assert [c[:2] for c in run] == [
        ["apt-get", "update"],
        ["debian/rules", "clean"],
        ["apt-get", "build-dep"],
        ["debian/rules", "binary-headers"],
    ]
    builds = [c for c in calls(lxc) if "debian/rules" in c]
    assert len(builds) == 2
    assert all(f"--user={os.getuid()}" in c for c in builds)


def test_build_current_directory(ckt, lxc, tree, monkeypatch, tmp_path):
    monkeypatch.chdir(tree)
    code, _, _ = ckt(
        *("--verbose", "kernel", "build", "--targets", "binary-aws", "--output", str(tmp_path))
    )
    assert code == 0
    assert (tmp_path / "linux-image.deb").exists()
    assert ["debian/rules", "binary-aws"] in commands(lxc)


def test_build_with_fakeroot_if_needed(ckt, lxc, tree):
    (tree / "debian/rules").write_text("#!/usr/bin/make -f\n")
    assert ckt("kernel", "build", ".", "aws")[0] == 0
    assert ["fakeroot", "debian/rules", "clean"] in commands(lxc)
    assert not any(c[0] == "debian/rules" for c in commands(lxc))


@pytest.mark.parametrize(("status", "started"), [("Running", False), ("Stopped", True)])
def test_build_starts_container(ckt, lxc, tree, status, started):
    set_container(lxc, status)
    assert ckt("kernel", "build", ".", "aws")[0] == 0
    assert (["start", "ckt-resolute"] in calls(lxc)) == started
    assert not any(c[0] == "launch" for c in calls(lxc))


def test_failed_build_shows_log_and_unmounts(ckt, lxc, tree):
    (lxc / "fail").write_text("binary-headers")
    code, out, err = ckt("--quiet", "kernel", "build", ".", "aws")
    assert (code, out) == (1, "")
    assert "(exit status 2)" in err
    assert "command output" in err
    assert "build.log" in err
    assert calls(lxc)[-1][:3] == ["config", "device", "remove"]


def test_never_deletes_below_the_mounted_tree(ckt, lxc, tree):
    assert ckt("kernel", "build", ".", "aws")[0] == 0
    for command in commands(lxc):
        if "-delete" in command:
            assert command[2:6] == ["-maxdepth", "1", "-type", "f"]
        if command[0] == "rm":
            assert command[1] == "-f"
            assert all(path.endswith(".deb") for path in command[2:])


@pytest.mark.parametrize("partial", [False, True])
def test_build_without_environment(ckt, lxc, tree, partial):
    if partial:
        set_container(lxc, "Running", ready=False)
    else:
        (lxc / "containers").write_text("[]")
    code, _, err = ckt("kernel", "build", ".", "aws")
    assert code == 1
    assert '"ckt kernel build-setup resolute"' in err
    assert commands(lxc) == []
    assert not (tree.parent / "debs").exists()


@pytest.fixture
def series_file(tmp_path):
    path = tmp_path / "series.yaml"
    path.write_text("{'26.04': {codename: resolute}, '27.04': {codename: next}}")
    return str(path)


def test_setup_creates_everything(ckt, lxc, series_file, tmp_path):
    (lxc / "containers").write_text("[]")
    (lxc / "pools").write_text("[]")
    code, out, err = ckt("kernel", "build-setup", "26.04", "--series-file", series_file)
    assert (code, out) == (0, ""), err
    done = calls(lxc)
    launch = ["launch", "ubuntu:resolute", "ckt-resolute", "--config=user.ckt-series=resolute"]
    assert done.index(["init", "--auto"]) < done.index(launch)
    assert [c[1] for c in commands(lxc) if c[0] == "apt-get"] == [
        "update",
        "dist-upgrade",
        "install",
        "build-dep",
    ]
    assert done[-1] == ["config", "set", "ckt-resolute", "user.ckt-ready=true"]
    assert "command output" in (tmp_path / "state/ckt/build-setup-resolute.log").read_text()


def test_setup_updates_existing(ckt, lxc, series_file, tree):
    """The current directory is called resolute."""
    set_container(lxc, "Stopped")
    assert ckt("kernel", "build-setup", ".", "--series-file", series_file)[0] == 0
    assert ["start", "ckt-resolute"] in calls(lxc)
    assert not any(c[0] in ("launch", "init") for c in calls(lxc))


def test_setup_uses_daily_image_before_release(ckt, lxc, series_file):
    (lxc / "containers").write_text("[]")
    assert ckt("kernel", "build-setup", "next", "--series-file", series_file)[0] == 0
    assert ["launch", "ubuntu-daily:next", "ckt-next"] in [c[:3] for c in calls(lxc)]


def test_failed_setup_is_not_ready(ckt, lxc, series_file):
    (lxc / "fail").write_text("build-dep")
    code, _, err = ckt("kernel", "build-setup", "resolute", "--series-file", series_file)
    assert code == 1
    assert "command output" in err
    assert not any(c[:2] == ["config", "set"] for c in calls(lxc))


def test_setup_outside_series_directory(ckt, lxc, series_file, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code, _, err = ckt("kernel", "build-setup", ".", "--series-file", series_file)
    assert code == 1
    assert "not named after a series" in err
    assert calls(lxc) == []


def test_setup_without_lxd(ckt, series_file, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    code, _, err = ckt("kernel", "build-setup", "resolute", "--series-file", series_file)
    assert code == 1
    assert "snap install lxd" in err


def test_build_needs_kernel_with_series(ckt):
    assert ckt("kernel", "build", "resolute")[0] == 2


def test_build_outside_a_tree(ckt, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code, _, err = ckt("kernel", "build")
    assert code == 1
    assert "not an Ubuntu kernel tree" in err


def test_find_tree(tree):
    assert find_tree(".", "aws") == find_tree(".", "linux-aws") == tree
    with pytest.raises(CktError):
        find_tree(".", "gcp")


def test_series_of_unreleased_tree(tree):
    write_changelog(
        tree,
        "linux-aws (7.0.0-2.2) UNRELEASED; urgency=medium\n\n  * change\n\n"
        "linux-aws (7.0.0-1.1) resolute-proposed; urgency=medium\n",
    )
    found = read_tree(tree)
    assert (found.version, found.series) == ("7.0.0-2.2", "resolute")


@pytest.fixture
def built(ckt, lxc, tree):
    """Build a tree that is a git repository, and add what a real build creates in it."""
    (tree / ".gitignore").write_text("/debian/build\n/debian/control\n*.patch\n")
    (tree / "debian/linux-tools-common.service").touch()
    git.run("init", "-q", cwd=tree)
    git.run("add", ".", cwd=tree)
    assert ckt("kernel", "build", ".", "aws")[0] == 0
    (tree / "debian/build/build-aws").mkdir(parents=True)
    (tree / "debian/build/build-aws/vmlinux").write_text("x" * 5000)
    (tree / "debian/linux-image-aws").mkdir()
    (tree / "debian/bpftool/usr").mkdir(parents=True)
    (tree / "debian/bpftool/usr/bpftool").touch()
    (tree / "debian/control").write_text("Source: linux-aws\n\nPackage: bpftool\n")
    return tree


def test_clean(ckt, built):
    source_files = git.run("ls-files", cwd=built).splitlines()
    (built / "debian/mine.patch").touch()
    code, _, _ = ckt("kernel", "clean", ".", "aws")
    assert code == 0
    left = {str(p.relative_to(built)) for p in built.rglob("*") if p.is_file()}
    assert {p for p in left if not p.startswith(".git/")} == {*source_files, "debian/mine.patch"}
    assert not (built / "debian/build").exists()
    assert not (built / "debian/linux-image-aws").exists()
    assert not (built / "debian/bpftool").exists()
    assert not (built.parent / "debs").exists()
    assert state.all_builds() == []


def test_clean_keeps_tracked_files(ckt, built):
    git.run("add", "-f", "debian/control", cwd=built)
    assert ckt("kernel", "clean", ".", "aws")[0] == 0
    assert (built / "debian/control").exists()


def test_clean_keeps_other_files_in_output(ckt, built, tmp_path):
    other = tmp_path / "out"
    assert ckt("kernel", "build", ".", "aws", "--output", str(other))[0] == 0
    (other / "mine.deb").touch()
    assert ckt("kernel", "clean", ".", "aws")[0] == 0
    # Both the first and the second output directory.
    assert [p.name for p in other.iterdir()] == ["mine.deb"]
    assert not (built.parent / "debs").exists()


def test_clean_all(ckt, built, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert ckt("kernel", "clean", "--all")[0] == 0
    assert not (built / "debian/build").exists()
    assert state.all_builds() == []
    assert "No builds" in ckt("kernel", "clean", "--all")[2]


def test_nothing_is_deleted_during_a_build(ckt, lxc, built):
    with state.lock(state.tree_lock(built), ""), state.lock("ckt-resolute", "", shared=True):
        code, _, err = ckt("kernel", "clean", ".", "aws")
        assert (code, "a build is running" in err) == (1, True)
        for command in ("purge", "stop"):
            code, _, err = ckt("kernel", command)
            assert (code, "in use" in err) == (1, True)
        assert "a build is running" in ckt("kernel", "build", ".", "aws")[2]
    assert (built / "debian/build").exists()
    assert not any(c[0] in ("delete", "stop") for c in calls(lxc))


def test_purge(ckt, lxc, series_file):
    containers = [
        {"name": "ckt-next", "status": "Running", "config": {"user.ckt-series": "next"}},
        {"name": "ckt-resolute", "status": "Stopped", "config": {"user.ckt-ready": "true"}},
        {"name": "ckt-mine", "status": "Running", "config": {}},
    ]
    (lxc / "containers").write_text(json.dumps(containers))
    assert ckt("kernel", "purge", "26.04", "--series-file", series_file)[0] == 0
    assert [c for c in calls(lxc) if c[0] == "delete"] == [["delete", "--force", "ckt-resolute"]]
    assert ckt("kernel", "purge")[0] == 0
    assert [c[2] for c in calls(lxc) if c[0] == "delete"] == [
        "ckt-resolute",
        "ckt-next",
        "ckt-resolute",
    ]


def test_purge_unknown(ckt, lxc, series_file):
    code, _, err = ckt("kernel", "purge", "next", "--series-file", series_file)
    assert (code, "cannot find" in err) == (1, True)


def status_rows(ckt):
    code, out, err = ckt("kernel", "build-status", "--no-headers")
    assert code == 0, err
    environments, builds = out.split("\n\n")
    return environments.split(), builds.split()


def test_status(ckt, lxc, built):
    environments, build = status_rows(ckt)
    assert environments == ["ckt-resolute", "resolute", "ready", "running"]
    assert build[:4] == ["linux-aws", "7.0.0-1.1", "resolute", "built"]
    assert build[5:] == ["1", str(built), str(built.parent / "debs/linux-aws_7.0.0-1.1")]


def test_status_of_failed_and_interrupted_builds(ckt, lxc, built):
    (lxc / "fail").write_text("clean")
    assert ckt("kernel", "build", ".", "aws")[0] == 1
    assert status_rows(ckt)[1][3] == "failed"
    build = state.find_build(built)
    build.outcome = state.Outcome.BUILDING
    build.save()
    assert status_rows(ckt)[1][3] == "interrupted"
    with state.lock(state.tree_lock(built), ""):
        assert status_rows(ckt)[1][3] == "building"


def test_status_without_lxd(ckt, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    code, _, err = ckt("kernel", "build-status")
    assert code == 0
    assert "warning: cannot list build environments" in err


def write_stamps(tree, version="7.0.0-1.1"):
    """Leave behind what a finished build does."""
    (tree / "debian/control").write_text("Package: bpftool\n")
    (tree / "debian/changelog").write_text(f"linux-aws ({version}) resolute; urgency=medium\n")
    stamps = tree / "debian/stamps"
    stamps.mkdir()
    for name in (
        *("prepare-perarch", "build-perarch", "install-arch-headers", "install-headers"),
        *("prepare-aws", "build-aws", "install-aws"),
    ):
        (stamps / f"stamp-{name}").touch()
    return stamps


def makes(state):
    return [c for c in commands(state) if c[0] in ("make", "debian/rules")]


def test_incremental(ckt, lxc, built):
    stamps = write_stamps(built)
    (lxc / "calls").write_text("")
    code, out, err = ckt("kernel", "build", ".", "aws", "--incremental")
    assert code == 0, err
    assert [c[-2:] for c in makes(lxc)] == [["binary-headers", "ckt-binary"]]
    assert not any(c[0] == "apt-get" for c in commands(lxc))
    # The tools and the configuration are kept.
    assert sorted(p.name for p in stamps.iterdir()) == [
        "stamp-build-perarch",
        "stamp-install-arch-headers",
        "stamp-prepare-aws",
        "stamp-prepare-perarch",
    ]


def test_incremental_after_config_change(ckt, lxc, built):
    stamps = write_stamps(built)
    config = built / "debian.aws/config/annotations"
    config.parent.mkdir()
    config.touch()
    os.utime(config, (2**32, 2**32))
    assert ckt("kernel", "build", ".", "aws", "--incremental")[0] == 0
    assert not (stamps / "stamp-prepare-aws").exists()
    assert (stamps / "stamp-prepare-perarch").exists()


def test_incremental_without_earlier_build(ckt, lxc, tree):
    code, _, err = ckt("kernel", "build", ".", "aws", "--incremental")
    assert (code, "doing a full one" in err) == (0, True)
    assert [c[1] for c in makes(lxc)] == ["clean", "binary-headers"]


@pytest.mark.parametrize("option", [["--incremental"], ["--compile", "."]])
def test_output_of_another_version_is_kept(ckt, lxc, built, option):
    stamps = write_stamps(built, version="6.0.0-1.1")
    (lxc / "calls").write_text("")
    code, _, err = ckt("kernel", "build", ".", "aws", *option)
    assert (code, "6.0.0-1.1" in err) == (1, True)
    assert (stamps / "stamp-build-aws").exists()
    assert commands(lxc) == []


def test_compile(ckt, lxc, built):
    stamps = write_stamps(built)
    (built / "drivers/net").mkdir(parents=True)
    (built / "drivers/net/dummy.c").touch()
    module = built / "debian/build/build-aws/drivers/net/dummy.ko"
    module.parent.mkdir(parents=True)
    module.touch()
    (lxc / "calls").write_text("")
    code, out, err = ckt(
        *("kernel", "build", ".", "aws", "--compile", "drivers/net"),
        *("--compile", "drivers/net/dummy.c", "--compile", "drivers/net/dummy.ko"),
    )
    assert (code, out) == (0, f"{module}\n"), err
    assert "command output" in err
    [make] = [c for c in calls(lxc) if "ckt-compile" in c]
    assert "--env=CKT_COMPILE=drivers/net/ drivers/net/dummy.o drivers/net/dummy.ko" in make
    assert len(makes(lxc)) == 1
    assert (stamps / "stamp-build-aws").exists()
    assert status_rows(ckt)[1][3] == "built"


def test_compile_in_a_new_tree(ckt, lxc, tree):
    assert ckt("kernel", "build", ".", "aws", "--compile", ".")[0] == 0
    assert [c[1] for c in makes(lxc)] == ["clean", "-f"]
    assert status_rows(ckt)[1][3] == "compiled"
    assert ckt("kernel", "clean", ".", "aws")[0] == 0
    assert not (tree.parent / "debs").exists()


def test_failed_compile(ckt, lxc, built):
    write_stamps(built)
    (lxc / "fail").write_text("ckt-compile")
    code, _, err = ckt("kernel", "build", ".", "aws", "--compile", ".")
    assert code == 1
    assert err.count("command output") == 1
    code, _, err = ckt("--quiet", "kernel", "build", ".", "aws", "--compile", ".")
    assert err.count("command output") == 1


@pytest.mark.parametrize(
    "path", ["/etc", "../x", "nope", "nope/x.o", "a b", "$(x)", "debian/rules"]
)
def test_bad_compile_path(tree, path):
    with pytest.raises(CktError, match="cannot compile"):
        incremental.make_goal(tree, path)


def test_compile_excludes_other_modes(ckt):
    assert ckt("kernel", "build", "--compile", ".", "--incremental")[0] == 2
    assert ckt("kernel", "build", "--compile", ".", "--targets", "clean")[0] == 2


def test_modpost_adds_symbols_of_other_modules(tmp_path):
    (tmp_path / "scripts/mod").mkdir(parents=True)
    modpost = tmp_path / "scripts/mod/modpost"
    modpost.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > arguments\n')
    modpost.chmod(0o755)
    symbols = "0x1\ta\tvmlinux\tX\t\n0x2\tb\tnet/one\tX\t\n0x3\tc\tnet/two\tX\t\n"
    (tmp_path / "Module.symvers").write_text(symbols)
    (tmp_path / "modules.order").write_text("net/one.o\n")
    command = ["sh", str(MODPOST), "-o", "Module.symvers", "-T", "modules.order"]
    subprocess.run(command, cwd=tmp_path, check=True)
    arguments = (tmp_path / "arguments").read_text().split()
    assert arguments == ["-i", "ckt.symvers.in", "-o", "ckt.symvers", "-T", "modules.order"]
    assert (tmp_path / "ckt.symvers.in").read_text() == "0x3\tc\tnet/two\tX\t\n"
    assert (tmp_path / "Module.symvers").read_text() == symbols


def test_stop(ckt, lxc, series_file):
    arguments = ("kernel", "stop", "26.04", "--series-file", series_file)
    assert ckt(*arguments)[0] == 0
    assert calls(lxc)[-1] == ["stop", "ckt-resolute"]
    set_container(lxc, "Stopped")
    code, _, err = ckt(*arguments)
    assert (code, "No build environments are running" in err) == (0, True)
    assert calls(lxc)[-1][0] == "list"


def test_steps_of_full_builds_are_recorded(ckt, lxc, built):
    def load():
        return state.load_steps("resolute", "linux-aws")

    assert load() == 2
    write_stamps(built)
    state.save_steps("resolute", "linux-aws", 40)
    # Neither says how long a full build is.
    assert ckt("kernel", "build", ".", "aws", "--incremental")[0] == 0
    assert ckt("kernel", "build", ".", "aws", "--targets", "binary-aws")[0] == 0
    (lxc / "fail").write_text("binary-debs")
    assert ckt("kernel", "build", ".", "aws")[0] == 1
    assert ckt("kernel", "clean", ".", "aws")[0] == 0
    assert load() == 40
    (lxc / "fail").write_text("nothing")
    assert ckt("kernel", "build", ".", "aws")[0] == 0
    assert load() == 2


def test_records_of_other_versions_can_be_read(built):
    path = next((state.directory("builds")).glob("*.json"))
    path.write_text(json.dumps({**json.loads(path.read_text()), "steps": 5}))
    assert state.find_build(built).source == "linux-aws"


@pytest.mark.parametrize("options", [[], ["--incremental"], ["--compile", "."]])
def test_jobs(ckt, lxc, built, options):
    write_stamps(built)
    limits = {"--env=DEB_BUILD_OPTIONS=parallel=6", "--env=JOBS=6"}

    def build_calls():
        return [c for c in calls(lxc) if "debian/rules" in c]

    assert not any(limits & set(c) for c in build_calls())
    before = len(build_calls())
    assert ckt("kernel", "build", ".", "aws", "--jobs", "6", *options)[0] == 0
    assert build_calls()[before:]
    assert all(limits <= set(c) for c in build_calls()[before:])


def test_jobs_must_be_positive(ckt, tree):
    assert ckt("kernel", "build", ".", "aws", "--jobs", "0")[0] == 2
