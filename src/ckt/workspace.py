"""Run the kernel packaging of a tree in its build container."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from git_ckt import output

from ckt import state
from ckt.environment import APT_ENV
from ckt.lxd import Container
from ckt.progress import Steps
from ckt.tree import KernelTree, needs_root

# The linux-main-modules-* packages are not built from the kernel tree, so there are
# none that match a local build.
BUILD_ENV = {"do_linux_main_modules_depends": "false"}

EXTRA_RULES = Path(__file__).with_name("rules.mk")
MODPOST = Path(__file__).with_name("modpost.sh")


@dataclass(frozen=True)
class Workspace:
    container: Container
    tree: KernelTree
    directory: str
    """In the container. The packages are written here, next to the tree."""
    jobs: int | None = None
    """How many to run at once, or None for one per CPU thread."""

    @property
    def source(self) -> str:
        return f"{self.directory}/linux"

    def prepare(self) -> None:
        """Clean the tree, and install what its packaging depends on."""
        output.info("Installing build dependencies.")
        self.container.execute("apt-get", "update", env=APT_ENV)
        self.run_rules("clean")
        self.container.execute(
            *("apt-get", "build-dep", "-y", "--no-install-recommends", self.source), env=APT_ENV
        )

    def run_rules(self, *targets: str, steps: Steps | None = None) -> None:
        """Run targets of debian/rules."""
        self._run("debian/rules", *targets, steps=steps)

    def compile(self, goals: list[str]) -> None:
        """Run make for the kernel in the existing build output, showing what it prints."""
        modpost = f"{self.directory}/{MODPOST.name}"
        self.container.push(MODPOST, modpost, mode="0755")
        env = {"CKT_COMPILE": " ".join(goals), "CKT_MODPOST": modpost}
        self._run(*self._extra_rules("ckt-compile"), env=env, show=True)

    def build_flavours(self, steps: Steps) -> None:
        """Build the packages of all flavours, but not those shared between them."""
        self._run(*self._extra_rules("binary-headers", "ckt-binary"), steps=steps)

    def packages(self) -> list[str]:
        """Return the paths of the packages in the container."""
        return self.container.list_files(self.directory, "*.deb", "*.ddeb")

    def _extra_rules(self, *targets: str) -> list[str]:
        path = f"{self.directory}/{EXTRA_RULES.name}"
        self.container.push(EXTRA_RULES, path)
        return ["make", "-f", "debian/rules", "-f", path, *targets]

    def _run(
        self,
        *command: str,
        env: dict[str, str] | None = None,
        show: bool = False,
        steps: Steps | None = None,
    ) -> None:
        # The first is for the kernel, and the second for perf, which ignores the first.
        jobs = {"DEB_BUILD_OPTIONS": f"parallel={self.jobs}", "JOBS": str(self.jobs)}
        # Running all of a build with fakeroot is not needed for most trees. For DKMS
        # modules, their packaging still calls fakeroot by itself.
        fakeroot = ["fakeroot"] if needs_root(self.tree.path) else []
        self.container.execute(
            *(*fakeroot, *command),
            uid=os.getuid(),
            gid=os.getgid(),
            cwd=self.source,
            env={"HOME": self.directory, **BUILD_ENV, **(jobs if self.jobs else {}), **(env or {})},
            show=show,
            steps=steps,
        )


@contextmanager
def open_workspace(
    container: Container, tree: KernelTree, jobs: int | None = None
) -> Iterator[Workspace]:
    # Trees of the same series share a container, so keep their files apart.
    tree_id = state.tree_id(tree.path)
    workspace = Workspace(container, tree, f"/build/{tree_id}", jobs)
    owner = ("-o", str(os.getuid()), "-g", str(os.getgid()))
    container.start()
    container.execute("install", "-d", *owner, workspace.directory)
    # Never recurse here, as the tree itself is mounted below.
    container.execute(
        *("find", workspace.directory, "-maxdepth", "1", "-type", "f", "-delete"),
    )
    with container.mounted(f"tree-{tree_id}", tree.path, workspace.source):
        yield workspace
