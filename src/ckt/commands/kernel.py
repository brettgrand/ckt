"""ckt kernel <command>: work with Ubuntu kernels."""

import hashlib
import os
from pathlib import Path
from typing import Annotated

import typer
from git_ckt import output
from git_ckt.commands import kernel as git_kernel
from git_ckt.commands.common import split_list
from git_ckt.errors import CktError

from ckt.environment import APT_ENV, find_environment, set_up
from ckt.tree import find_codename, find_tree, read_tree

app = typer.Typer(help="Build Ubuntu kernels and manage their trees.", no_args_is_help=True)
app.add_typer(git_kernel.app, name="git", help='Manage kernel trees, as "git ckt kernel" does.')

DEFAULT_TARGETS = "binary-headers,binary-debs"

# The linux-main-modules-* packages are not built from the kernel tree, so there are
# none that match a local build.
BUILD_ENV = {"do_linux_main_modules_depends": "false"}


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
    name = set_up(find_codename(series, series_file))
    output.info(f"{name} is ready.")


@app.command()
def build(
    series: Annotated[
        str | None,
        typer.Argument(
            metavar="series",
            help='Series version or codename, e.g. "26.04" or "resolute", or "." to use the '
            "current directory. Builds the tree in the current directory if omitted.",
        ),
    ] = None,
    kernel: Annotated[
        str | None,
        typer.Argument(
            metavar="kernel", help='Cloned kernel to build. The leading "linux-" is optional.'
        ),
    ] = None,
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
    if series and not kernel:
        raise typer.BadParameter("a kernel is required with a series", param_hint="kernel")
    if os.getuid() == 0:
        raise CktError("cannot build as root: run ckt as the owner of the tree")
    tree = read_tree(find_tree(series, kernel) if series else Path.cwd())

    default_output = tree.path.parent / "debs" / f"{tree.source}_{tree.version}"
    destination = (output_path or default_output).resolve()
    log = destination / "build.log"
    container = find_environment(tree.series, log)
    try:
        destination.mkdir(parents=True, exist_ok=True)
        log.write_bytes(b"")
    except OSError as e:
        raise CktError(f"cannot write to {destination}: {e}") from e

    # Trees of the same series share a container, so keep their files apart.
    tree_id = hashlib.sha256(os.fsencode(tree.path)).hexdigest()[:12]
    work = f"/build/{tree_id}"
    source = f"{work}/linux"
    uid, gid = os.getuid(), os.getgid()

    output.info(f"Building {tree.source} {tree.version} for {tree.series}. Log: {log}")
    container.start()
    # The packages are written to the directory above the tree.
    container.execute("install", "-d", "-o", str(uid), "-g", str(gid), work)
    container.execute("find", work, "-maxdepth", "1", "-type", "f", "-delete")

    def rules(*names: str) -> None:
        container.execute(
            *("fakeroot", "debian/rules", *names),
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
        names = split_list(targets)
        output.info(f"Building {', '.join(names)}.")
        rules(*names)

    packages = container.list_files(work, "*.deb", "*.ddeb")
    if packages:
        container.pull(packages, destination)
        container.execute("rm", "-f", *packages)
    for package in packages:
        typer.echo(destination / Path(package).name)
    output.info(f"Built {len(packages)} packages into {destination}.")
