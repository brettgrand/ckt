from git_ckt import git
from git_ckt.errors import CktError

from ckt import cli


def test_version(ckt):
    code, out, _ = ckt("version")
    assert code == 0
    assert out.strip() == cli.package_version("ckt")


def test_help_lists_commands(ckt):
    code, out, _ = ckt("help")
    assert code == 0
    assert "version" in out


def test_help_for_command(ckt):
    code, out, _ = ckt("help", "version")
    assert code == 0
    assert "ckt version" in out


def test_unknown_command(ckt):
    assert ckt("bogus")[0] == 2


def test_conflicting_verbosity(ckt):
    assert ckt("--quiet", "--verbose", "version")[0] == 2


def test_ckt_error_is_reported_without_traceback(ckt, monkeypatch):
    def fail(_):
        raise CktError("cannot frob")

    monkeypatch.setattr(cli, "package_version", fail)
    assert ckt("--quiet", "version") == (1, "", "error: cannot frob\n")


def test_git_ckt_error_and_verbosity_are_shared(ckt, monkeypatch, tmp_path):
    monkeypatch.setattr(
        cli, "package_version", lambda _: git.run("rev-parse", "HEAD", cwd=tmp_path)
    )
    code, out, err = ckt("--verbosity", "debug", "version")
    assert (code, out) == (1, "")
    assert "debug: git" in err
    assert 'error: cannot run "git rev-parse HEAD"' in err
