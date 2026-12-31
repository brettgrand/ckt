"""Turn the packaging of a kernel into that of a new one derived from it."""

import os
import re
import shutil
from ast import literal_eval
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from email.utils import format_datetime
from pathlib import Path

from git_ckt import git
from git_ckt.errors import CktError
from git_ckt.series import MAIN_TYPE

# What new kernels start with. Those of the main kernel are below 1000.
FIRST_RELEASE = "1000.0"

# Only there in the main kernel.
_MAIN_ONLY = ["config/README.rst", "upstream-realtime", "upstream-stable"]

_UPDATE_CONF = """\
# WARNING: we do not create update.conf when we are not a
# derivative. Various cranky components make use of this.
# If we start unconditionally creating update.conf we need
# to fix at least cranky close and cranky rebase.
"""


@dataclass(frozen=True)
class Plan:
    """What to change in all packages of a new kernel."""

    parent: str
    name: str
    version: str
    """Version of the series, e.g. "26.04"."""
    codename: str
    parent_directory: str
    """Where the packaging of the parent is in the kernel tree, e.g. "debian.master"."""
    parent_repository: list[str]
    """URL of the kernel tree of the parent, and its branch if known."""
    flavours: dict[str, str]
    """The new name of each flavour to keep."""
    dropped: list[str]
    """The flavours that are not kept."""
    arches: dict[str, list[str]]
    """The architectures of each flavour to keep."""
    author: str
    email: str

    @property
    def directory(self) -> str:
        return f"debian.{self.name.removeprefix('linux-')}"

    @property
    def all_arches(self) -> list[str]:
        return sorted({arch for arches in self.arches.values() for arch in arches})


def make_plan(
    tree: Path,
    *,
    parent: str,
    name: str,
    version: str,
    codename: str,
    repository: list[str],
    flavours: list[str] | None,
    arches: list[str] | None,
) -> Plan:
    """Read the packaging of the parent from its kernel tree, as of the last commit.

    Keeps all flavours and architectures unless given. The flavours are those of the parent.
    """
    env = git.run("show", "HEAD:debian/debian.env", cwd=tree)
    match = re.search(r"^DEBIAN=(\S+)", env, re.MULTILINE)
    if not match:
        raise CktError(f"cannot read {tree / 'debian/debian.env'}: DEBIAN is not set")
    directory = match[1]
    prefix = f"{directory}/control.d/vars."
    paths = git.run("ls-tree", "-r", "--name-only", "HEAD", f"{directory}/", cwd=tree).splitlines()
    known = {
        path.removeprefix(prefix): _read_arches(git.run("show", f"HEAD:{path}", cwd=tree))
        for path in paths
        if path.startswith(prefix)
    }
    if not known:
        raise CktError(f"cannot derive from {parent}: no flavours in {directory}")
    _check("flavour", flavours, known, parent)
    _check("architecture", arches, {a for found in known.values() for a in found}, parent)

    kept = {
        flavour: [a for a in found if arches is None or a in arches]
        for flavour, found in known.items()
        if flavours is None or flavour in flavours
    }
    kept = {flavour: found for flavour, found in kept.items() if found}
    if not kept:
        raise CktError(f"cannot create {name}: none of the flavours are for {', '.join(arches)}")
    renamed = _rename_flavours(list(known), name)
    # Fails if git does not know who the user is, so do it before changing anything.
    author, email = _find_identity(tree)
    plan = Plan(
        parent=parent,
        name=name,
        version=version,
        codename=codename,
        parent_directory=directory,
        parent_repository=repository,
        flavours={flavour: renamed[flavour] for flavour in kept},
        dropped=[flavour for flavour in known if flavour not in kept],
        arches=kept,
        author=author,
        email=email,
    )
    if any(path.startswith(f"{plan.directory}/") for path in _top_directories(tree)):
        raise CktError(f"cannot create {name}: {parent} already has a {plan.directory}")
    return plan


def convert(path: Path, package_type: str, package: str, url: str, plan: Plan) -> None:
    """Change a repository that was just created from the one of the parent, and commit it.

    Takes the name of the new source package, and the URL of its repository.
    """
    if package_type == MAIN_TYPE:
        directory = path / plan.directory
        _convert_kernel(path, directory, url, plan)
        paths = [plan.directory, "debian/debian.env", "Ubuntu.md"]
    else:
        directory = path / "debian"
        _convert_dependent(directory, package_type, url, plan)
        paths = ["debian"]

    # Set like this for kernels without variants, and until there is a real tracking bug.
    (directory / "variants").write_text("--\n")
    today = datetime.now().astimezone()
    if package_type == MAIN_TYPE or (directory / "tracking-bug").exists():
        (directory / "tracking-bug").write_text(f"- d{today:%Y.%m.%d}\n")
    old_version = _start_changelog(directory / "changelog", package, today, plan)

    git.run("add", "--all", "--", *paths, cwd=path)
    message = (
        f"UBUNTU: [Packaging] Start {package} from {plan.parent} {old_version}\n\nIgnore: yes\n"
    )
    identity = ["-c", f"user.name={plan.author}", "-c", f"user.email={plan.email}"]
    git.run(*identity, "commit", "--quiet", "--signoff", f"--message={message}", cwd=path)


def _convert_kernel(path: Path, directory: Path, url: str, plan: Plan) -> None:
    # The one of the parent stays, as the annotations refer to it and rebases update it.
    shutil.copytree(path / plan.parent_directory, directory, symlinks=True)
    for name in _MAIN_ONLY:
        (directory / name).unlink(missing_ok=True)

    for file in directory.glob("control.d/vars.*"):
        flavour = file.name.removeprefix("vars.")
        if flavour not in plan.flavours:
            file.unlink()
            continue
        _edit(file, lambda text, f=flavour: _convert_vars(text, plan.arches[f], plan))
        file.rename(file.with_name(f"vars.{plan.flavours[flavour]}"))
    for file in directory.glob("rules.d/*.mk"):
        flavours = [new for f, new in plan.flavours.items() if file.stem in plan.arches[f]]
        if flavours:
            _edit(file, lambda text, names=flavours: _set_flavours(text, names))
        # Others, such as hooks.mk, are not for an architecture.
        elif re.search(r"^flavours\s*[:?]?=", _read(file), re.MULTILINE):
            file.unlink()

    _edit(directory / "control.stub.in", lambda text: _set_vcs(text, url, "=SERIES="))
    _edit(directory / "control.stub.in", lambda text: _keep_arches(text, plan))
    installer = directory / "d-i/kernel-versions"
    if installer.exists():
        _edit(installer, lambda text: _convert_installer(text, plan))
    annotations = directory / "config/annotations"
    annotations.write_text(_make_annotations(_read(annotations), plan))

    (directory / "etc").mkdir(exist_ok=True)
    conf = [f"RELEASE_REPO={plan.parent_repository[0]}"]
    conf += [f"SOURCE_RELEASE_BRANCH={branch}" for branch in plan.parent_repository[1:2]]
    conf.append(f"DEBIAN_MASTER={plan.parent_directory}")
    (directory / "etc/update.conf").write_text(_UPDATE_CONF + "\n".join(conf) + "\n")
    _edit(
        path / "debian/debian.env",
        lambda text: re.sub(r"^DEBIAN=.*", f"DEBIAN={plan.directory}", text, flags=re.MULTILINE),
    )
    upstream = _split_version(_read_version(directory / "changelog"))[0]
    (path / "Ubuntu.md").write_text(
        f"""\
Name:    {plan.name}
Version: {upstream}
Series:  {plan.version} ({plan.codename})
Description:
    This is the source code for the Ubuntu linux kernel for the {plan.version} series. This
    source tree is used to produce the flavours: {", ".join(plan.flavours.values())}.
"""
    )


def _convert_dependent(directory: Path, package_type: str, url: str, plan: Plan) -> None:
    """Convert the packaging of a package that goes with the kernel."""
    for name in ("control.common", "control.stub"):
        if (directory / name).exists():
            _edit(directory / name, lambda text: _set_vcs(text, url, "@SERIES@"))
    if (directory / "package.config").exists():
        _edit(directory / "package.config", lambda text: _convert_package_config(text, plan))
    if package_type != "meta":
        return

    # These need any one flavour to be installed for the build, so do not lose it.
    first = next(iter(plan.flavours.values()))
    names = plan.flavours | dict.fromkeys(plan.dropped, first)
    for name in ("control.common", "rules"):
        _edit(directory / name, lambda text: _replace_flavours(text, names))
    for file in (directory / "control.d").iterdir():
        # The others are for the main kernel, such as "virtual".
        if file.name not in plan.flavours:
            file.unlink()
            continue
        new = plan.flavours[file.name]
        _edit(file, lambda text, flavour=new: _convert_meta(text, flavour, plan))
        file.rename(file.with_name(new))


def _convert_vars(text: str, arches: list[str], plan: Plan) -> str:
    text = re.sub(r'^arch=".*"', f'arch="{" ".join(arches)}"', text, flags=re.MULTILINE)
    return _replace_flavours(text, plan.flavours)


def _set_flavours(text: str, flavours: list[str]) -> str:
    return re.sub(
        r"^(flavours\s*[:?]?=).*",
        lambda match: f"{match[1]} {' '.join(flavours)}",
        text,
        flags=re.MULTILINE,
    )


def _set_vcs(text: str, url: str, series: str) -> str:
    """Set the repository, which has a placeholder for the series at the end."""
    url = f"{url.rsplit('/', 1)[0]}/{series}"
    return re.sub(r"^Vcs-Git:.*", lambda _: f"Vcs-Git: {url}", text, flags=re.MULTILINE)


def _keep_arches(text: str, plan: Plan) -> str:
    """Drop the other architectures of binary packages, and packages that have none left."""
    paragraphs = []
    for paragraph in re.split(r"\n{2,}", text):
        match = re.search(r"^Architecture:[ \t]*(.*)", paragraph, re.MULTILINE)
        arches = match[1].split() if match else []
        if arches and not {"all", "any", "ARCH", "linux-any"} & set(arches):
            kept = [arch for arch in arches if arch in plan.all_arches]
            if not kept:
                continue
            paragraph = paragraph.replace(match[0], f"Architecture: {' '.join(kept)}")
        paragraphs.append(paragraph)
    return "\n\n".join(paragraphs).rstrip("\n") + "\n"


def _convert_meta(text: str, flavour: str, plan: Plan) -> str:
    paragraphs = re.split(
        r"\n{2,}", _keep_arches(_replace_flavours(text, plan.flavours), plan).strip()
    )
    # Without the name of the flavour, e.g. linux-lowlatency, it is a package of the parent.
    own = re.compile(rf"^Package:.*-{re.escape(flavour)}(?![\w-])", re.MULTILINE)
    return "\n\n".join(p for p in paragraphs if own.search(p)) + "\n"


def _convert_package_config(text: str, plan: Plan) -> str:
    """Convert what to sign, and for which flavours to build modules."""
    lines = []
    for line in text.splitlines():
        match line.split():
            case ["sign", arch, _, _, flavour, *_]:
                if arch not in plan.arches.get(flavour, []):
                    continue
                line = _replace_word(line, flavour, plan.flavours[flavour])
            case ["build", flavour, *arches]:
                kept = [arch for arch in arches if arch in plan.arches.get(flavour, [])]
                if not kept:
                    continue
                line = f"build {plan.flavours[flavour]} {' '.join(kept)}"
            # From older packages of the parent.
            case ["transitional" | "migrate", *_] | ["#", *_]:
                continue
        lines.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n") + "\n"


def _convert_installer(text: str, plan: Plan) -> str:
    lines = []
    for line in text.splitlines():
        fields = line.split()
        if fields and not line.startswith("#"):
            arch, _, flavour, *_ = fields
            if arch not in plan.arches.get(flavour, []):
                continue
            line = _replace_word(
                _replace_flavours(line, plan.flavours), flavour, plan.flavours[flavour]
            )
        lines.append(line)
    return "\n".join(lines) + "\n"


def _make_annotations(text: str, plan: Plan) -> str:
    """Return annotations that give the same configuration as those of the parent."""
    pairs = {
        f"{arch}-{flavour}": f"{arch}-{plan.flavours[flavour]}"
        for flavour, arches in plan.arches.items()
        for arch in arches
    }
    match = re.search(r"^# FLAVOUR_DEP: (.*)", text, re.MULTILINE)
    # Dependencies are not followed any further, so use those of the parent.
    dependencies = literal_eval(match[1]) if match else {}
    dependencies = {new: dependencies.get(old, old) for old, new in pairs.items()}
    lines = [
        "# Menu: HEADER",
        "# FORMAT: 4",
        f"# ARCH: {' '.join(plan.all_arches)}",
        f"# FLAVOUR: {' '.join(sorted(pairs.values()))}",
        f"# FLAVOUR_DEP: {dict(sorted(dependencies.items()))}",
        "",
        f'include "../../{plan.parent_directory}/config/annotations"',
    ]
    if match:
        # So what the parent sets for its own flavours is not found, and has to be repeated.
        for option, policy in re.findall(r"^(CONFIG_\w+)\s+policy<(\{.*?\})>", text, re.MULTILINE):
            own = {pairs[k]: v for k, v in literal_eval(policy).items() if k in pairs}
            if own:
                note = f"note<'same as {plan.parent}'>"
                lines += ["", f"{option:<47} policy<{own}>", f"{option:<47} {note}"]
    return "\n".join(lines) + "\n"


def _start_changelog(changelog: Path, package: str, today: datetime, plan: Plan) -> str:
    """Add the first entry of a new kernel, and return the version of the parent."""
    old = _read_version(changelog)
    upstream, separator = _split_version(old)
    entry = f"""\
{package} ({upstream}{separator}{FIRST_RELEASE}) {plan.codename}; urgency=medium

  * Initial packaging, derived from {plan.parent} {old}

 -- {plan.author} <{plan.email}>  {format_datetime(today)}

"""
    _edit(changelog, lambda text: entry + text)
    return old


def _read_version(changelog: Path) -> str:
    match = re.match(r"\S+ \((\S+)\)", _read(changelog))
    if not match:
        raise CktError(f"cannot read {changelog}: no entries")
    return match[1]


def _split_version(version: str) -> tuple[str, str]:
    """Return the upstream version, and what separates it from that of the package."""
    # Meta packages of older series have a dot.
    match = re.match(r"(\d+\.\d+\.\d+)([-.])\d", version)
    if not match:
        raise CktError(f'cannot derive from version "{version}"')
    return match[1], match[2]


def _rename_flavours(flavours: list[str], name: str) -> dict[str, str]:
    """Return the new names of all flavours, e.g. "foo" and "foo-64k" for "aws" and "aws-64k"."""
    # Flavours have no version, e.g. "aws" in linux-aws-7.3.
    new = re.sub(r"-\d+\.\d+$", "", name.removeprefix("linux-"))
    base = min(flavours, key=len)
    if all(flavour == base or flavour.startswith(f"{base}-") for flavour in flavours):
        return {flavour: new + flavour.removeprefix(base) for flavour in flavours}
    return {flavour: f"{new}-{flavour}" for flavour in flavours}


def _replace_flavours(text: str, names: dict[str, str]) -> str:
    """Replace flavours at the end of the names of packages, e.g. linux-image-generic."""
    pattern = "|".join(map(re.escape, names))
    return re.sub(rf"(?<=-)({pattern})(?![\w-])", lambda match: names[match[1]], text)


def _replace_word(line: str, old: str, new: str) -> str:
    return re.sub(rf"(?<!\S){re.escape(old)}(?!\S)", lambda _: new, line, count=1)


def _find_identity(tree: Path) -> tuple[str, str]:
    """Return the name and email address of the user, preferably those for Debian packages."""
    name, email = os.environ.get("DEBFULLNAME"), os.environ.get("DEBEMAIL")
    if not name or not email:
        # The date is after it.
        ident = re.match(r"(.*) <(.*)> ", git.run("var", "GIT_AUTHOR_IDENT", cwd=tree))
        name, email = name or ident[1], email or ident[2]
    return name, email


def _read_arches(text: str) -> list[str]:
    match = re.search(r'^arch="(.*)"', text, re.MULTILINE)
    return match[1].split() if match else []


def _check(kind: str, wanted: Iterable[str] | None, known: Iterable[str], parent: str) -> None:
    for item in wanted or []:
        if item not in known:
            available = ", ".join(sorted(known))
            raise CktError(f'cannot find {kind} "{item}" in {parent}: it has {available}')


def _top_directories(tree: Path) -> list[str]:
    names = git.run("ls-tree", "-d", "--name-only", "HEAD", cwd=tree).splitlines()
    return [f"{name}/" for name in names]


# Changelogs have a few characters that are not UTF-8.
def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="surrogateescape")


def _edit(path: Path, change: Callable[[str], str]) -> None:
    text = change(_read(path))
    path.write_text(text, encoding="utf-8", errors="surrogateescape")
