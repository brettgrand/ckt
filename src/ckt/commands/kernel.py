"""ckt kernel <command>: work with Ubuntu kernels."""

import os
import subprocess
from pathlib import Path
from typing import Annotated

import typer
from git_ckt import output
from git_ckt.commands import kernel as git_kernel
from git_ckt.commands.common import split_list
from git_ckt.errors import CktError

from ckt import environment, state
from ckt.clean import clean as clean_tree
from ckt.environment import APT_ENV
from ckt.lxd import Container
from ckt.state import Build, Outcome
from ckt.tree import KernelTree, find_codename, find_tree, needs_root, read_tree

app = typer.Typer(help="Build Ubuntu kernels and manage their trees.", no_args_is_help=True)
app.add_typer(git_kernel.app, name="git", help='Manage kernel trees, as "git ckt kernel" does.')

DEFAULT_TARGETS = "binary-headers,binary-debs"

# The linux-main-modules-* packages are not built from the kernel tree, so there are
# none that match a local build.
BUILD_ENV = {"do_linux_main_modules_depends": "false"}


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
        str,
        typer.Option(
            "--targets", metavar="TARGET,...", help="Targets of debian/rules to build, in order."
        ),
    ] = DEFAULT_TARGETS,
    output_path: Annotated[
        Path | None,
        typer.Option(
            "--output",
            metavar="PATH",
            help="Directory for the packages and the build log. Defaults to "
            '"debs/<source>_<version>" next to the tree.',
        ),
    ] = None,
) -> None:
    """Build the packages of a kernel in an LXD container.

    Builds the files in the tree as they are, including uncommitted changes, for the
    architecture of this machine. Each build starts with "debian/rules clean".

    Create the container first with "ckt kernel build-setup <series>".
    """
    if os.getuid() == 0:
        raise CktError("cannot build as root: run ckt as the owner of the tree")
    tree = _select_tree(series, kernel)
    default_output = tree.path.parent / "debs" / f"{tree.source}_{tree.version}"
    destination = (output_path or default_output).resolve()
    busy = f"cannot build {tree.path}: a build is running"
    with environment.in_use(tree.series), state.lock(state.tree_lock(tree.path), busy):
        _build(tree, split_list(targets), destination)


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


@app.command()
def purge(
    series: Annotated[
        str | None,
        typer.Argument(
            metavar="series",
            help='Series version or codename, or "." to use the name of the current directory. '
            "Deletes the environments of all series if omitted.",
        ),
    ] = None,
    series_file: git_kernel.SeriesFile = None,
) -> None:
    """Delete build environments.

    Build output is kept, use "ckt kernel clean" for that. LXD stays set up.
    """
    environments = environment.find_all()
    if series:
        codename = find_codename(series, series_file)
        environments = [e for e in environments if e.series == codename]
        if not environments:
            raise CktError(f"cannot find a build environment for {codename}")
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


def _select_tree(series: str | None, kernel: str | None) -> KernelTree:
    if series and not kernel:
        raise typer.BadParameter("a kernel is required with a series", param_hint="kernel")
    return read_tree(find_tree(series, kernel) if series else Path.cwd())


def _build(tree: KernelTree, targets: list[str], destination: Path) -> None:
    log = destination / "build.log"
    container = environment.find_environment(tree.series, log)
    try:
        destination.mkdir(parents=True, exist_ok=True)
        log.write_bytes(b"")
    except OSError as e:
        raise CktError(f"cannot write to {destination}: {e}") from e

    previous = state.find_build(tree.path)
    build = Build(
        *(str(tree.path), tree.source, tree.version, tree.series, str(destination)),
        files=previous.files if previous else {},
    )
    files = build.files.setdefault(str(destination), [])
    files += [log.name] if log.name not in files else []
    build.save()
    output.info(f"Building {tree.source} {tree.version} for {tree.series}. Log: {log}")
    try:
        packages = _build_packages(tree, targets, container)
        names = [Path(package).name for package in packages]
        # Record them first, so that they can be cleaned if copying fails.
        files += [name for name in names if name not in files]
        build.save()
        if packages:
            container.pull(packages, destination)
            container.execute("rm", "-f", *packages)
        build.outcome = Outcome.BUILT
    except CktError:
        build.outcome = Outcome.FAILED
        raise
    finally:
        build.save()
    for name in names:
        typer.echo(destination / name)
    output.info(f"Built {len(names)} packages into {destination}.")


def _build_packages(tree: KernelTree, targets: list[str], container: Container) -> list[str]:
    """Build in the container, and return the paths of the packages there."""
    # Trees of the same series share a container, so keep their files apart.
    tree_id = state.tree_id(tree.path)
    work = f"/build/{tree_id}"
    source = f"{work}/linux"
    uid, gid = os.getuid(), os.getgid()

    container.start()
    # The packages are written to the directory above the tree.
    container.execute("install", "-d", "-o", str(uid), "-g", str(gid), work)
    container.execute("find", work, "-maxdepth", "1", "-type", "f", "-delete")

    # Running all of a build with fakeroot is slow. Where the packaging does not need
    # that, it still calls fakeroot by itself for DKMS modules.
    fakeroot = ["fakeroot"] if needs_root(tree.path) else []

    def rules(*names: str) -> None:
        container.execute(
            *(*fakeroot, "debian/rules", *names),
            uid=uid,
            gid=gid,
            cwd=source,
            env={"HOME": work, **BUILD_ENV},
        )

    with container.mounted(f"tree-{tree_id}", tree.path, source):
        output.info("Installing build dependencies.")
        container.execute("apt-get", "update", env=APT_ENV)
        rules("clean")
        container.execute(
            *("apt-get", "build-dep", "-y", "--no-install-recommends", source), env=APT_ENV
        )
        output.info(f"Building {', '.join(targets)}.")
        rules(*targets)
    return container.list_files(work, "*.deb", "*.ddeb")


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
