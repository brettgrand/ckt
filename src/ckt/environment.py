"""The build environments: an LXD container for each series."""

import os
from pathlib import Path

from git_ckt import output
from git_ckt.errors import CktError

from ckt import lxd
from ckt.lxd import Container

# Set on a container once everything is installed in it.
READY = "user.ckt-ready"

APT_ENV = {"DEBIAN_FRONTEND": "noninteractive"}

# What "debian/rules clean" needs, which generates the debian/control that lists the rest.
BASE_PACKAGES = ["build-essential", "debhelper", "fakeroot", "gawk", "python3"]

# Series up to jammy have their archives in sources.list, later ones in ubuntu.sources.
ENABLE_SOURCES = """\
if [ -f /etc/apt/sources.list.d/ubuntu.sources ]; then
    sed -i 's/^Types: deb$/Types: deb deb-src/' /etc/apt/sources.list.d/ubuntu.sources
else
    sed -i 's/^# *deb-src /deb-src /' /etc/apt/sources.list
fi"""


def set_up(series: str) -> str:
    """Create the build environment of a series, or update it, and return its name."""
    container = Container(_name(series), _log_path(series))
    output.info(f"Setting up {container.name}. Log: {container.log}")
    lxd.ensure_initialized()
    if container.info() is None:
        image = lxd.find_image(series)
        output.info(f"Creating container {container.name} from {image}.")
        container.create(image)
    else:
        container.start()

    output.info("Installing kernel build dependencies.")
    container.execute("sh", "-c", ENABLE_SOURCES)
    container.execute("apt-get", "update", env=APT_ENV)
    container.execute("apt-get", "dist-upgrade", "-y", env=APT_ENV)
    container.execute("apt-get", "install", "-y", *BASE_PACKAGES, env=APT_ENV)
    # Those of the generic kernel. Builds add what else their tree needs.
    container.execute(
        *("apt-get", "build-dep", "-y", "--no-install-recommends"),
        *("-o", "APT::Get::Only-Source=true", "linux"),
        env=APT_ENV,
    )
    lxd.run("config", "set", container.name, f"{READY}=true")
    return container.name


def find_environment(series: str, log: Path) -> Container:
    """Return the container of a series, which may be stopped. Fails if it is not set up."""
    container = Container(_name(series), log)
    info = container.info()
    if info is None or READY not in info["config"]:
        raise CktError(
            f"cannot build for {series}: no build environment. "
            f'Create it with "ckt kernel build-setup {series}".'
        )
    return container


def _name(series: str) -> str:
    return f"ckt-{series}"


def _log_path(series: str) -> Path:
    """Return the path of a new, empty log."""
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    log = state / "ckt" / f"build-setup-{series}.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_bytes(b"")
    except OSError as e:
        raise CktError(f"cannot write to {log}: {e}") from e
    return log
