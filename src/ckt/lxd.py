"""Thin wrapper around the lxc client."""

import json
import shlex
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from git_ckt import output
from git_ckt.errors import CktError

from ckt.progress import StatusLine, Steps

# Lines of the log to show when a command in a container fails.
LOG_TAIL = 20


def run(*args: str) -> str:
    """Run lxc and return its stdout."""
    return _run("lxc", *args)


def _run(*command: str) -> str:
    output.debug(shlex.join(command))
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    except FileNotFoundError as e:
        raise CktError(
            f'cannot find {command[0]}: install LXD with "sudo snap install lxd" first'
        ) from e
    except OSError as e:
        raise CktError(f"cannot run {command[0]}: {e}") from e
    if result.returncode != 0:
        raise CktError(f'cannot run "{shlex.join(command)}"\n{result.stderr.strip()}')
    return result.stdout


def ensure_initialized() -> None:
    """Set up LXD with its defaults, unless it has a storage pool already."""
    if not json.loads(run("storage", "list", "--format", "json")):
        output.info("Setting up LXD with its default storage pool and network.")
        _run("lxd", "init", "--auto")


def find_image(series: str) -> str:
    """Return the Ubuntu image of a series, a daily one if it is not released yet."""
    released = f"ubuntu:{series}"
    try:
        run("image", "info", released)
    except CktError:
        output.verbose(f"No image {released}, using a daily one.")
        return f"ubuntu-daily:{series}"
    return released


@dataclass(frozen=True)
class Container:
    name: str
    log: Path
    """Where the output of the commands run in the container goes."""

    def info(self) -> dict[str, Any] | None:
        """Return the state of the container, or None if there is none."""
        found = json.loads(run("list", f"^{self.name}$", "--format", "json"))
        return found[0] if found else None

    def create(self, image: str, config: Mapping[str, str]) -> None:
        options = [f"--config={key}={value}" for key, value in config.items()]
        run("launch", image, self.name, *options)
        self._wait_until_ready()

    def start(self) -> None:
        """Start the container if it is not running."""
        info = self.info()
        if info and info["status"] != "Running":
            output.verbose(f"Starting container {self.name}.")
            run("start", self.name)
        self._wait_until_ready()

    def _wait_until_ready(self) -> None:
        # Wait for the network. The exit status also reflects unrelated warnings.
        self._popen(["cloud-init", "status", "--wait"])

    def execute(
        self,
        *command: str,
        uid: int = 0,
        gid: int = 0,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        show: bool = False,
        steps: Steps | None = None,
    ) -> None:
        """Run a command, as root by default. Its output is shown if verbose, or always.

        Otherwise, a status line shows that it is running.
        """
        returncode = self._popen(command, uid, gid, cwd, env, show, steps)
        if returncode != 0:
            message = f'cannot run "{shlex.join(command)}" (exit status {returncode})'
            lines = self.log.read_text(errors="replace").splitlines()
            tail = [] if show and not output.is_quiet() else lines[-LOG_TAIL:]
            raise CktError("\n".join([message, *tail, f"The full log is in {self.log}."]))

    @contextmanager
    def mounted(self, device: str, source: Path, target: str) -> Iterator[None]:
        """Mount a host directory. User IDs are the same on both sides."""
        if device not in run("config", "device", "list", self.name).split():
            run(
                *("config", "device", "add", self.name, device, "disk"),
                *(f"source={source}", f"path={target}", "shift=true"),
                # Do not keep the container from starting if an interrupted
                # build left this behind and the directory is gone.
                "required=false",
            )
        try:
            yield
        finally:
            try:
                run("config", "device", "remove", self.name, device)
            except CktError as e:
                output.warning(f"cannot unmount {source} from {self.name}: {e}")

    def list_files(self, directory: str, *patterns: str) -> list[str]:
        """Return the paths of the files directly in a directory that match a pattern."""
        names = [arg for pattern in patterns for arg in ("-o", "-name", pattern)][1:]
        found = run(
            *("exec", self.name, "--", "find", directory, "-maxdepth", "1", "-type", "f"),
            *("(", *names, ")"),
        )
        return sorted(found.splitlines())

    def push(self, source: Path, target: str, mode: str = "0644") -> None:
        run("file", "push", f"--mode={mode}", str(source), f"{self.name}{target}")

    def pull(self, files: Sequence[str], target: Path) -> None:
        run("file", "pull", *(f"{self.name}{path}" for path in files), f"{target}/")

    def _popen(
        self,
        command: Sequence[str],
        uid: int = 0,
        gid: int = 0,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        show: bool = False,
        steps: Steps | None = None,
    ) -> int:
        args = ["lxc", "exec", self.name, f"--user={uid}", f"--group={gid}"]
        args += [f"--cwd={cwd}"] if cwd else []
        args += [f"--env={key}={value}" for key, value in (env or {}).items()]
        args += ["--", *command]
        output.debug(shlex.join(args))
        with self.log.open("ab") as log:
            log.write(f"$ {shlex.join(command)}\n".encode())
            log.flush()
            try:
                process = subprocess.Popen(
                    args,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                )
            except OSError as e:
                raise CktError(f"cannot run lxc: {e}") from e
            # On Ctrl+C, leaving this block waits for lxc, which gets the signal too.
            display = output.info if show else output.verbose
            with process, StatusLine(steps, enabled=not show) as status:
                for line in process.stdout:
                    log.write(line)
                    text = line.decode(errors="replace").rstrip()
                    status.update(text)
                    display(text)
        return process.returncode
