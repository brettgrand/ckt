# ckt

A command-line tool to simplify Canonical Kernel Team (CKT) operations.

## Install

Requires Python 3.12 or later, the default in Ubuntu 24.04 LTS (noble).

    uv tool install git+https://github.com/brettgrand/ckt

To install from a clone instead, so that changes to it take effect immediately:

    uv tool install --editable .

## Usage

    ckt help
    ckt help <command>
    ckt version

Global flags go before the command: `--quiet`, `--brief` (default), `--verbose`,
or `--verbosity <level>`, which also accepts `debug` and `trace`.

### Managing kernel trees

`ckt kernel git <command>` is the same as `git ckt kernel <command>` of
[git-ckt](https://github.com/brettgrand/git-ckt#usage), with the same arguments:

    ckt kernel git clone resolute linux --packages linux
    ckt kernel git status resolute

### Looking up a series or kernel

    ckt kernel series [<series> [<kernel>]]

This looks things up in the published
[kernel-series.yaml](https://kernel.ubuntu.com/info/kernel-series.yaml):

    ckt kernel series                                     # all series and their kernels
    ckt kernel series resolute                            # one series and its kernels
    ckt kernel series resolute aws                        # one kernel

For a series, it lists the fields, such as `supported`, and only the names of the kernels.

For a kernel, it prints the entry as it is written in the file, including comments. Aliases
such as `*swm-azure-blackout` are replaced by their values. Of the deployment blackouts,
only the current one is shown, or else the next one, or else the last one.

The file is only downloaded if it changed since the last time. The last copy is kept in
`~/.cache/ckt`, and used with a warning if the server cannot be reached.

`--series-file <path>` reads a local copy instead. The output is colored in a terminal,
unless the environment variable `NO_COLOR` is set.

### Starting a new kernel

    ckt kernel derive <series> <parent> <derivative>

This starts a new kernel from an existing one in the series:

    ckt kernel derive resolute aws foo                    # linux-foo, from linux-aws

- It creates a repository for each package of the parent that has one, in
  `<series>/linux-foo/<type>`. They start at the commits checked out in the parent.
- They share the objects of the parent, so they are quick to create and small, but the
  parent has to stay in place. What is not cloned of the parent yet is cloned first.
- Only the local repositories depend on the parent. Pushing one to a new remote sends its
  whole history, so the remote stands on its own.
- The parent is a remote called `parent`, which cannot be pushed to.
  `ckt kernel git pull` rebases onto it or merges it.
- It writes a suggested entry for `kernel-series.yaml` to
  `<series>/linux-foo/kernel-series.yaml`. Fill in the owner, and check the rest: the
  repositories in it do not exist yet.
- Repositories and entries that already exist are left alone.

The packaging is converted too, with one commit in each repository:

- `debian.foo` is made from the directory of the parent, which stays for rebases, and
  `debian.env`, `update.conf` and `Ubuntu.md` refer to the new kernel.
- Flavours are renamed after the kernel, e.g. `aws-64k` to `foo-64k`. Use `--flavours` to
  keep only some of those of the parent, and `--arches` for the architectures:

      ckt kernel derive resolute linux foo --flavours generic --arches amd64,arm64

- The configuration includes that of the parent, and starts out the same.
- Changelogs start at `1000.0`, above the entries of the parent.
- Commits and changelogs use `DEBFULLNAME` and `DEBEMAIL` if set, or else what git uses in
  the tree of the parent.

What is left to do by hand: texts such as package descriptions and `supported` in
`debian.foo/control.d/vars.*`, a real tracking bug, and changes to the configuration.
Snaps are left out.

### Building kernels

Builds run in an [LXD](https://canonical.com/lxd) container, one for each series.
Create it once:

    ckt kernel build-setup <series>

`<series>` is a version or codename, or `.` inside a directory named after a series.

    ckt kernel build-setup resolute

This creates the container `ckt-<series>` and installs the build dependencies of the
generic kernel. If LXD has no storage pool yet, it is set up with its defaults, as
`lxd init --auto` does. LXD has to be installed, and you have to be in the `lxd`
group. Run the command again to update the container, or if it was interrupted.

Then build:

    ckt kernel build [<series> <kernel>] [--targets <target>,...] [--output <path>]
                     [--jobs <number>]

This builds the packages of a cloned kernel, from the directory that
`ckt kernel git clone` was run in. Without arguments, it builds the tree in the
current directory, which can be any Ubuntu kernel tree:

    ckt kernel build resolute linux
    ckt kernel build . aws                                # inside the series directory
    ckt kernel build                                      # inside the kernel tree
    ckt kernel build resolute linux --targets binary-generic

- The tree is built as it is, including uncommitted changes, for the architecture
  of this machine. The series comes from the changelog.
- Each build starts with `debian/rules clean`, except for the
  [faster ones](#iterating-on-a-kernel) below.
- `--targets` are targets of `debian/rules`, by default `binary-headers` and
  `binary-debs`: the headers, and all architecture-dependent packages.
- Packages go into `debs/<source>_<version>` next to the tree, along with
  `build.log`. A progress bar compares the build with the last full one of the same
  series and kernel, or counts the steps if there is none. Use
  `ckt --verbose kernel build` to see the whole log instead.
- `--jobs` limits how many jobs run at once, e.g. to run several builds side by side.
  The default is one for each CPU thread.
- The packages do not depend on `linux-main-modules-*`, as there are none that
  match a local build.
- Build dependencies that are only in this tree are added to the container.

### Iterating on a kernel

After a change to a tree that has been built, compile only part of it, to see whether
that works:

    ckt kernel build --compile drivers/net/can
    ckt kernel build --compile drivers/net/dummy.ko       # prints the path of the module
    ckt kernel build --compile .                          # the kernel and all modules

Paths are relative to the kernel tree. Directories are compiled, but their modules are
not linked: use the path of a `.ko` for that. If it uses other modules, those have to
be compiled already. No packages are built. The output of the
compiler is shown, and also goes into `compile.log`.

To install and test the changes, rebuild the packages:

    ckt kernel build --incremental

This only compiles what changed, and also continues a build that failed or was
interrupted. It leaves out the packages with tools, such as `linux-perf`, so do a full
build after a change to those.

Both apply changes to the kernel configuration, and compile everything if there is no
earlier build. If the version in the changelog changed, a full build is needed.

These are for local iteration. Do a full build before relying on the result.

### Checking and cleaning up builds

    ckt kernel build-status
    ckt kernel clean [<series> <kernel> | --all]
    ckt kernel stop [<series>]
    ckt kernel purge [<series>]

`build-status` lists the build environments, and the latest build of each tree with
its state and where its output is. `built`, `failed` and `interrupted` are finished
builds, `building` is one that is running.

`clean` deletes all build output of a tree: the compiled files in it, and the
packages and logs of all its builds. It selects the tree like `build` does, or takes
`--all` for all trees that `build-status` lists. It only deletes files that a build
creates, and never those tracked by git.

`stop` stops the container of a series, or all of them, to free their memory. Builds
start it again when they need it.

`purge` deletes the build environment of a series, or all of them. It keeps build
output, and LXD stays set up.

None of these touch anything that a running build uses. Records of builds, locks and
setup logs are in `~/.local/state/ckt`.

## Development

    uv run --python 3.12 pytest
    uv run --python 3.12 ruff check

To add a command, create `src/ckt/commands/<name>.py` with a plain typer function
and register it in `src/ckt/cli.py`:

    app.command("<name>")(<module>.<function>)

Commands that act on a kernel belong in `src/ckt/commands/kernel.py`. Follow the
Canonical CLI standards (DE013).

`ckt` depends on [git-ckt](https://github.com/brettgrand/git-ckt). Use its modules
instead of duplicating them:

- `git_ckt.errors`: raise `CktError("cannot ...")` for expected failures.
- `git_ckt.output`: print messages (stderr). Results go to stdout.
- `git_ckt.git`: run git commands.
- `git_ckt.series`: read `kernel-series.yaml`.

`uv.lock` pins the git-ckt commit. To move to the latest one:

    uv lock --upgrade-package git-ckt

## License

Copyright 2026 Canonical Ltd.

Licensed under the GNU General Public License, version 3 only. See
[LICENSE](LICENSE).
