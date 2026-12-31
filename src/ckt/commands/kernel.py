"""ckt kernel <command>: work with Ubuntu kernels."""

import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer
from git_ckt import output
from git_ckt.commands import kernel as git_kernel
from git_ckt.commands.common import split_list
from git_ckt.errors import CktError, SeriesNotFoundError

from ckt import derive, environment, incremental, kernel_series, state
from ckt.clean import clean as clean_tree
from ckt.environment import Environment
from ckt.highlight import highlight
from ckt.progress import Steps, count_steps
from ckt.state import Build, Outcome
from ckt.tree import KernelTree, find_codename, find_tree, read_tree
from ckt.workspace import open_workspace

app = typer.Typer(help="Build Ubuntu kernels and manage their trees.", no_args_is_help=True)
app.add_typer(git_kernel.app, name="git", help='Manage kernel trees, as "git ckt kernel" does.')

DEFAULT_TARGETS = ["binary-headers", "binary-debs"]

# Arguments of the commands that work on a single tree.
TreeSeries = Annotated[
    str | None,
    typer.Argument(
        metavar="series",
        help='Series version or codename, e.g. "26.04" or "resolute", or "." to use the '
        "current directory. Uses the tree in the current directory if omitted.",
    ),
]
TreeKernel = Annotated[
    str | None,
    typer.Argument(metavar="kernel", help='Cloned kernel. The leading "linux-" is optional.'),
]


# Argument of the commands that work on existing build environments.
EnvironmentSeries = Annotated[
    str | None,
    typer.Argument(
        metavar="series",
        help='Series version or codename, or "." to use the name of the current directory. '
        "Acts on the environments of all series if omitted.",
    ),
]


@app.command("build-setup")
def build_setup(
    series: git_kernel.SeriesName,
    series_file: git_kernel.SeriesFile = None,
) -> None:
    """Create the build environment of a series, or update it.

    This is an LXD container called "ckt-<series>" with the build dependencies
    of the generic kernel. If LXD has no storage pool yet, it is set up with its
    defaults.
    """
    name = environment.set_up(find_codename(series, series_file))
    output.info(f"{name} is ready.")


@app.command()
def build(
    series: TreeSeries = None,
    kernel: TreeKernel = None,
    targets: Annotated[
        str | None,
        typer.Option(
            "--targets",
            metavar="TARGET,...",
            help='Targets of debian/rules to build, in order. Defaults to "binary-headers" and '
            '"binary-debs".',
        ),
    ] = None,
    reuse: Annotated[
        bool,
        typer.Option(
            "--incremental",
            help="Only rebuild what changed since the last build, and its packages. Leaves out "
            "the tools, such as perf.",
        ),
    ] = False,
    goals: Annotated[
        list[str] | None,
        typer.Option(
            "--compile",
            metavar="PATH",
            help='Only compile a file or directory of the tree, e.g. "drivers/net/can", without '
            'building packages. Use "." for the kernel and all modules. Can be repeated.',
        ),
    ] = None,
    output_path: Annotated[
        Path | None,
        typer.Option(
            "--output",
            metavar="PATH",
            help="Directory for the packages and the logs. Defaults to "
            '"debs/<source>_<version>" next to the tree.',
        ),
    ] = None,
    jobs: Annotated[
        int | None,
        typer.Option(
            "--jobs",
            metavar="NUMBER",
            min=1,
            help="How many jobs to run at once. Defaults to one for each CPU thread.",
        ),
    ] = None,
) -> None:
    """Build the packages of a kernel in an LXD container.

    Builds the files in the tree as they are, including uncommitted changes, for the
    architecture of this machine. Starts with "debian/rules clean", unless --incremental
    or --compile is used to continue from the last build.

    Create the container first with "ckt kernel build-setup <series>".
    """
    if goals and (reuse or targets):
        raise typer.BadParameter("--compile cannot be used with --incremental or --targets")
    if os.getuid() == 0:
        raise CktError("cannot build as root: run ckt as the owner of the tree")
    tree = _select_tree(series, kernel)
    default_output = tree.path.parent / "debs" / f"{tree.source}_{tree.version}"
    destination = (output_path or default_output).resolve()
    busy = f"cannot build {tree.path}: a build is running"
    with environment.in_use(tree.series), state.lock(state.tree_lock(tree.path), busy):
        if goals:
            paths = [incremental.make_goal(tree.path, g) for g in goals]
            _compile(tree, paths, destination, jobs=jobs)
        else:
            names = split_list(targets) if targets else None
            _build(tree, names, destination, reuse=reuse, jobs=jobs)


@app.command()
def clean(
    series: TreeSeries = None,
    kernel: TreeKernel = None,
    every: Annotated[
        bool, typer.Option("--all", help='Clean all trees listed by "ckt kernel build-status".')
    ] = False,
) -> None:
    """Delete all build output of a kernel, including its packages and logs.

    Source files are left alone, as is anything else in the output directories.
    """
    if not every:
        clean_tree(_select_tree(series, kernel).path)
        return
    if series:
        raise typer.BadParameter("--all cannot be used with a series")
    builds = state.all_builds()
    if not builds:
        output.info("No builds to clean.")
    for build in builds:
        clean_tree(Path(build.tree))


@app.command("series")
def show_series(
    series: Annotated[
        str | None,
        typer.Argument(
            metavar="series",
            help='Series version or codename, e.g. "26.04" or "resolute", or "." to use the '
            "name of the current directory. Lists all series and their kernels if omitted.",
        ),
    ] = None,
    kernel: Annotated[
        str | None,
        typer.Argument(
            metavar="kernel",
            help='Kernel in the series. The leading "linux-" is optional. Lists the '
            "kernels of the series if omitted.",
        ),
    ] = None,
    path: git_kernel.SeriesFile = None,
) -> None:
    """Show what kernel-series.yaml says about a series or kernel.

    Lists the fields of the series, or of all of them, and the names of its kernels.

    With a kernel, prints its entry as it is written in the published file, except that
    values defined elsewhere in the file ("*name") are filled in, and only the current,
    next or else last deployment blackout is shown.

    The file is only downloaded if it changed since the last time. If the server cannot
    be reached, the last copy is used.
    """
    content = kernel_series.read(path)
    with _resolve_series(series) as name:
        if name and kernel:
            content = kernel_series.extract(content, name, kernel, path)
            content = kernel_series.shorten_blackouts(content)
        else:
            content = kernel_series.summarize(content, name, path)
    if sys.stdout.isatty() and not os.environ.get("NO_COLOR"):
        content = highlight(content)
    typer.echo(content, nl=False)


@app.command("derive")
def derive_kernel(
    series: git_kernel.SeriesName,
    parent: Annotated[
        str,
        typer.Argument(
            metavar="parent",
            help='Kernel in the series to derive from. The leading "linux-" is optional.',
        ),
    ],
    derivative: Annotated[
        str,
        typer.Argument(
            metavar="derivative",
            help='Name of the new kernel. The leading "linux-" is added if missing.',
        ),
    ],
    flavours: Annotated[
        str | None,
        typer.Option(
            "--flavours",
            metavar="FLAVOUR,...",
            help='Flavours of the parent to keep, e.g. "generic,generic-64k". They are renamed '
            "after the new kernel. Defaults to all of them.",
        ),
    ] = None,
    arches: Annotated[
        str | None,
        typer.Option(
            "--arches",
            metavar="ARCH,...",
            help='Architectures to keep, e.g. "amd64,arm64". Defaults to those of the parent.',
        ),
    ] = None,
    path: git_kernel.SeriesFile = None,
) -> None:
    """Start a new kernel from one in the series.

    Creates a repository for each package of the parent that has one, in
    <series>/<derivative>/<type>. They start at the commits checked out in the parent,
    and share its objects, so the parent has to stay in place. Parts of the parent that
    are not cloned yet are cloned first.

    Also writes a suggested entry for the new kernel to
    <series>/<derivative>/kernel-series.yaml.

    The packaging is converted, with one commit in each repository: names, flavours,
    architectures, a new changelog, and a configuration based on that of the parent.
    Snaps are left out.
    """
    content = kernel_series.read(path)
    with _resolve_series(series) as name:
        found = derive.find_parent(content, name, parent, path)
    new_name = derive.choose_name(derivative, found)
    root = Path("." if series == "." else found.codename)
    entry = derive.derive(
        found,
        new_name,
        root,
        series=series,
        series_file=path,
        flavours=split_list(flavours) if flavours else None,
        arches=split_list(arches) if arches else None,
    )
    typer.echo(entry)
    output.info(
        f"Created {new_name}. Texts such as package descriptions are still those of {found.name}."
    )


@app.command()
def stop(series: EnvironmentSeries = None, series_file: git_kernel.SeriesFile = None) -> None:
    """Stop the containers of build environments, to free their memory.

    Nothing is deleted. Builds start the container again when they need it.
    """
    environments = _select_environments(series, series_file)
    running = [e for e in environments if e.status == "running"]
    if not running:
        output.info("No build environments are running.")
    for found in running:
        environment.stop(found)
        output.info(f"Stopped {found.name}.")


@app.command()
def purge(series: EnvironmentSeries = None, series_file: git_kernel.SeriesFile = None) -> None:
    """Delete build environments.

    Build output is kept, use "ckt kernel clean" for that. LXD stays set up.
    """
    environments = _select_environments(series, series_file)
    if not environments:
        output.info("No build environments to delete.")
    for found in environments:
        environment.purge(found)
        output.info(f"Deleted {found.name}.")


@app.command("build-status")
def build_status(
    no_headers: Annotated[
        bool, typer.Option("--no-headers", help="Leave out the column headers.")
    ] = False,
) -> None:
    """Show the build environments, and the latest build of each tree.

    An environment is "ready" or, if setting it up did not finish, "incomplete".

    A build is "building", "built", "failed" or "interrupted". SIZE is the disk space
    that the build output in the tree takes up, and PKGS the number of packages in OUTPUT.
    """
    try:
        environments = environment.find_all()
    except CktError as e:
        output.warning(f"cannot list build environments: {e}")
    else:
        output.table(
            ["ENVIRONMENT", "SERIES", "STATE", "CONTAINER"],
            [
                (e.name, e.series, "ready" if e.ready else "incomplete", e.status)
                for e in environments
            ],
            show_headers=not no_headers,
            empty="No build environments.",
        )
    typer.echo()
    output.table(
        ["SOURCE", "VERSION", "SERIES", "STATE", "SIZE", "PKGS", "TREE", "OUTPUT"],
        map(_describe, state.all_builds()),
        show_headers=not no_headers,
        empty="No builds.",
    )


@contextmanager
def _resolve_series(series: str | None) -> Iterator[str | None]:
    """Provide the name of a series, and explain it if there is none for "."."""
    name = Path.cwd().name if series == "." else series
    try:
        yield name
    except SeriesNotFoundError as e:
        if series != ".":
            raise
        raise CktError(
            f'cannot use "." as the series: the current directory "{name}" '
            "is not named after a series"
        ) from e


def _select_environments(series: str | None, series_file: Path | None) -> list[Environment]:
    environments = environment.find_all()
    if series:
        codename = find_codename(series, series_file)
        environments = [e for e in environments if e.series == codename]
        if not environments:
            raise CktError(f"cannot find a build environment for {codename}")
    return environments


def _select_tree(series: str | None, kernel: str | None) -> KernelTree:
    if series and not kernel:
        raise typer.BadParameter("a kernel is required with a series", param_hint="kernel")
    return read_tree(find_tree(series, kernel) if series else Path.cwd())


def _create_log(destination: Path, name: str) -> Path:
    log = destination / name
    try:
        destination.mkdir(parents=True, exist_ok=True)
        log.write_bytes(b"")
    except OSError as e:
        raise CktError(f"cannot write to {destination}: {e}") from e
    return log


def _new_build(tree: KernelTree, destination: Path, previous: Build | None) -> Build:
    return Build(
        *(str(tree.path), tree.source, tree.version, tree.series, str(destination)),
        files=previous.files if previous else {},
    )


def _build(
    tree: KernelTree,
    targets: list[str] | None,
    destination: Path,
    *,
    reuse: bool,
    jobs: int | None,
) -> None:
    container = environment.find_environment(tree.series, destination / "build.log")
    if reuse and not incremental.can_reuse(tree):
        output.info("No build to continue from, doing a full one.")
        reuse = False
    previous = state.find_build(tree.path)
    known = state.load_steps(tree.series, tree.source)
    # Earlier versions of ckt did not save them.
    if not known and previous and previous.outcome == Outcome.BUILT:
        known = count_steps(Path(previous.output) / "build.log", DEFAULT_TARGETS)
    log = _create_log(destination, "build.log")
    build = _new_build(tree, destination, previous)
    # Other targets, and the changed files, are an unknown part of a full build.
    full = not reuse and not targets
    steps = Steps(known if full else 0)
    build.add_files(log.name)
    build.save()
    output.info(f"Building {tree.source} {tree.version} for {tree.series}. Log: {log}")
    try:
        with open_workspace(container, tree, jobs) as workspace:
            if reuse:
                incremental.refresh_config(tree)
                incremental.discard_flavours(tree)
                output.info("Building what changed.")
            else:
                workspace.prepare()
                output.info(f"Building {', '.join(targets or DEFAULT_TARGETS)}.")
            if reuse and not targets:
                workspace.build_flavours(steps)
            else:
                workspace.run_rules(*(targets or DEFAULT_TARGETS), steps=steps)
            packages = workspace.packages()
        names = [Path(package).name for package in packages]
        # Record them first, so that they can be cleaned if copying fails.
        build.add_files(*names)
        build.save()
        if packages:
            container.pull(packages, destination)
            container.execute("rm", "-f", *packages)
        build.outcome = Outcome.BUILT
        if full:
            state.save_steps(tree.series, tree.source, round(steps.done))
    except CktError:
        build.outcome = Outcome.FAILED
        raise
    finally:
        build.save()
    for name in names:
        typer.echo(destination / name)
    output.info(f"Built {len(names)} packages into {destination}.")


def _compile(tree: KernelTree, goals: list[str], destination: Path, *, jobs: int | None) -> None:
    container = environment.find_environment(tree.series, destination / "compile.log")
    reuse = incremental.can_reuse(tree)
    log = _create_log(destination, "compile.log")
    previous = state.find_build(tree.path)
    build = previous or _new_build(tree, destination, None)
    build.add_files(log.name, directory=str(destination))
    build.save()
    try:
        with open_workspace(container, tree, jobs) as workspace:
            if reuse:
                incremental.refresh_config(tree)
            else:
                workspace.prepare()
            workspace.compile(goals)
    except CktError:
        # The packages of an earlier build are still there, so leave its outcome.
        if previous is None:
            build.outcome = Outcome.FAILED
        raise
    else:
        if previous is None:
            build.outcome = Outcome.COMPILED
    finally:
        build.save()
    for goal in goals:
        if goal.endswith(".ko"):
            for module in sorted(tree.path.glob(f"debian/build/build-*/{goal}")):
                typer.echo(module)
    output.info(f"Compiled {', '.join(goals)}.")


def _describe(build: Build) -> tuple[str, ...]:
    """Return a table row."""
    tree, destination = Path(build.tree), Path(build.output)
    packages = [n for n in build.files.get(build.output, []) if n.endswith("deb")]
    present = sum((destination / name).is_file() for name in packages)
    outcome = build.current_outcome() if tree.is_dir() else "missing"
    return (
        *(build.source, build.version, build.series, str(outcome)),
        *(_disk_usage(tree / "debian/build"), str(present), _display(tree), _display(destination)),
    )


def _disk_usage(path: Path) -> str:
    if not path.is_dir():
        return "-"
    # Files can disappear while a build is running, so ignore errors.
    result = subprocess.run(["du", "-sh", path], capture_output=True, text=True)
    return result.stdout.split("\t")[0] or "-"


def _display(path: Path) -> str:
    home = Path.home()
    return f"~/{path.relative_to(home)}" if path.is_relative_to(home) else str(path)
