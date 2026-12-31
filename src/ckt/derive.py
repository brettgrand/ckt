"""Start a new kernel from one in a series: its repositories, and an entry for the series file."""

import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from git_ckt import git, output
from git_ckt.commands import kernel as git_kernel
from git_ckt.commands.derive import create_derived
from git_ckt.errors import CktError
from git_ckt.series import MAIN_TYPE

from ckt import kernel_series
from ckt.highlight import LOADER
from ckt.packaging import convert, make_plan

ENTRY_FILE = "kernel-series.yaml"

# The team of the main kernel. Kernels derived from it usually belong to the other one.
_MAIN_TEAM = "ubuntu-kernel"
_DERIVATIVE_TEAM = "canonical-kernel"

# What new kernels start with, until there is something to test.
_INVALID_TASKS = [
    "boot-testing",
    "automated-testing",
    "certification-testing",
    "regression-testing",
    "verification-testing",
]


@dataclass(frozen=True)
class Parent:
    """A kernel in the series file."""

    version: str
    """Version of the series."""
    codename: str
    name: str
    record: dict[str, Any]
    others: list[str]
    """Names of all kernels in the series."""

    @property
    def packages(self) -> dict[str, dict[str, Any]]:
        return {name: fields or {} for name, fields in self.record["packages"].items()}

    @property
    def cloneable_types(self) -> list[str]:
        """The types of the packages that have a repository."""
        return [f.get("type", MAIN_TYPE) for f in self.packages.values() if f.get("repo")]

    def find_package(self, package_type: str) -> tuple[str, dict[str, Any]]:
        """Return the name and fields of the package of a type."""
        return next(
            (name, fields)
            for name, fields in self.packages.items()
            if fields.get("type", MAIN_TYPE) == package_type
        )


def find_parent(content: str, series: str, kernel: str, path: Path | None) -> Parent:
    summary = yaml.load(kernel_series.summarize(content, series, path), Loader=LOADER)
    entry = yaml.load(kernel_series.extract(content, series, kernel, path), Loader=LOADER)
    ((version, fields),) = summary.items()
    ((name, record),) = entry.items()
    parent = Parent(version, fields["codename"], name, record or {}, fields["sources"])
    if not parent.record.get("packages") or MAIN_TYPE not in parent.cloneable_types:
        raise CktError(f"cannot derive from {name}: it has no repositories")
    return parent


def choose_name(derivative: str, parent: Parent) -> str:
    """Return the full name of a new kernel, after checking that it can be used."""
    name = derivative if derivative.startswith("linux-") else f"linux-{derivative}"
    # The rules for the names of Debian source packages.
    if not re.fullmatch(r"linux-[a-z0-9][a-z0-9+.-]*", name):
        raise CktError(f'cannot use "{derivative}" as a kernel name')
    if name in parent.others:
        raise CktError(f"cannot create {name}: already a kernel in {parent.codename}")
    return name


def derive(
    parent: Parent,
    name: str,
    root: Path,
    *,
    series: str,
    series_file: Path | None,
    flavours: list[str] | None,
    arches: list[str] | None,
) -> Path:
    """Create the repositories and the suggested entry, and return the path of the latter.

    Clones what is missing of the parent. The series is as given to the command.
    """
    entry = suggest_entry(parent, name)
    types = parent.cloneable_types
    missing = [t for t in types if not (root / parent.name / t).exists()]
    if missing:
        output.info(f"Cloning {parent.name} ({', '.join(missing)}) first.")
        git_kernel.clone(series, [parent.name], packages=",".join(missing), series_file=series_file)
    # Check all of them first, to not stop halfway.
    for package_type in types:
        path = root / parent.name / package_type
        if not git.is_repository(path) or not git.can_reference(path):
            raise CktError(f"cannot derive from {path}: not a full clone")

    plan = make_plan(
        root / parent.name / MAIN_TYPE,
        parent=parent.name,
        name=name,
        version=parent.version,
        codename=parent.codename,
        repository=parent.find_package(MAIN_TYPE)[1]["repo"],
        flavours=flavours,
        arches=arches,
    )
    output.info(
        f"Flavours: {', '.join(plan.flavours.values())}. "
        f"Architectures: {', '.join(plan.all_arches)}."
    )
    output.info(f"Committing as {plan.author} <{plan.email}>.")
    for package_type in types:
        path = root / name / package_type
        if path.exists():
            output.warning(f"{path} already exists, skipping it")
            continue
        old_package, fields = parent.find_package(package_type)
        package = _rename(old_package, parent.name, name)
        url = _suggest_url(fields["repo"][0], package, parent.codename)
        create_derived(root / parent.name / package_type, path)
        output.info(f"Converting the packaging of {package}.")
        try:
            convert(path, package_type, package, url, plan)
        except BaseException:
            # Nothing else has been done in it yet, so allow to try again.
            shutil.rmtree(path, ignore_errors=True)
            raise

    entry_path = root / name / ENTRY_FILE
    try:
        # It may have been edited since.
        with entry_path.open("x", encoding="utf-8") as file:
            file.write(entry)
    except FileExistsError:
        output.warning(f"{entry_path} already exists, leaving it as it is")
    except OSError as e:
        raise CktError(f"cannot write to {entry_path}: {e}") from e
    return entry_path


def suggest_entry(parent: Parent, name: str) -> str:
    """Return an entry like those of other new kernels, in place in the series file."""
    lines = [
        f"# Suggested entry for {name}, derived from {parent.name} in {parent.codename}.",
        "# The repositories do not exist yet, and the teams that own them are a guess.",
        f"'{parent.version}':",
        "  sources:",
        f"    {name}:",
    ]
    record = parent.record
    routing = record.get("routing")
    if isinstance(routing, str):
        lines.append(f"      routing: {routing}    # same as {parent.name}")
    elif routing:
        lines.append(f"      # TODO: routing, as {parent.name} has its own")
    lines.append("      variants: ['--']")
    if "package-relations" in record:
        lines.append(f"      package-relations: {record['package-relations']}")
    lines.append("      packages:")
    for package, fields in parent.packages.items():
        new_package = _rename(package, parent.name, name)
        lines.append(f"        {new_package}:")
        if "type" in fields:
            lines.append(f"          type: {fields['type']}")
        for key in ("repo", "repo-push"):
            if repository := fields.get(key):
                url = _suggest_url(repository[0], new_package, parent.codename)
                lines.append(f"          {key}: {_quote([url, *repository[1:2]])}")
    lines += [
        "      owner: TODO",
        "      supported: false",
        "      development: true",
        "      backport: false",
    ]
    if record.get("private"):
        lines.append("      private: true")
    lines += [
        f"      derived-from: {_quote([parent.version, parent.name])}",
        f"      invalid-tasks: {_quote(_INVALID_TASKS)}",
    ]
    return "\n".join(lines) + "\n"


def _rename(package: str, parent: str, name: str) -> str:
    """Return the name for a new kernel of a package, e.g. "linux-meta-aws"."""
    suffix = parent.removeprefix("linux")
    if package.endswith(suffix):
        return package.removesuffix(suffix) + name.removeprefix("linux")
    # A few are the other way around, e.g. "linux-bluefield-modules".
    if package.startswith(parent):
        return name + package.removeprefix(parent)
    raise CktError(f"cannot derive from {parent}: cannot rename its package {package}")


def _suggest_url(url: str, package: str, codename: str) -> str:
    """Return the usual URL for a package, on the server and in the team of an existing one."""
    if match := re.match(r"(?P<server>\S+://[^/]+/)~(?P<team>[^/]+)/", url):
        end = f"/ubuntu/+source/{package}/+git/{codename}"
        team_prefix = "~"
    elif match := re.match(r"(?P<server>[^/:]+:)(?P<team>[^/]+)/", url):
        end = f"/{package}--{codename}"
        team_prefix = ""
    else:
        return "TODO"
    team = _DERIVATIVE_TEAM if match["team"] == _MAIN_TEAM else match["team"]
    return f"{match['server']}{team_prefix}{team}{end}"


def _quote(items: list[str]) -> str:
    return f"[{', '.join(f"'{item}'" for item in items)}]"
