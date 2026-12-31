"""The packaging of new kernels, with a cut-down version of the real one."""

import subprocess

import pytest
from git_ckt.errors import CktError

from ckt.packaging import convert, make_plan

URL = "git://git.launchpad.net/~canonical-kernel/ubuntu/+source"

CHANGELOG = """\
SOURCE (7.0.0-61.61) resolute; urgency=medium

  * Something

 -- Someone <someone@example.com>  Tue, 29 Dec 2026 12:15:07 +0800
"""

KERNEL = {
    "debian/debian.env": "DEBIAN=debian.master\n",
    "Ubuntu.md": "Name:    linux\n",
    "debian.master/changelog": CHANGELOG.replace("SOURCE", "linux"),
    "debian.master/tracking-bug": "1234 2026.12.28-1\n",
    "debian.master/variants": "-7.0\n--\n",
    "debian.master/upstream-stable": "7.0.1\n",
    "debian.master/config/annotations": """\
# Menu: HEADER
# FORMAT: 4
# ARCH: amd64 arm64 s390x
# FLAVOUR: amd64-generic arm64-generic arm64-generic-64k s390x-generic

CONFIG_A                                        policy<{'arm64': 'y', 'arm64-generic-64k': 'n'}>
""",
    "debian.master/control.d/vars.generic": """\
arch="amd64 arm64 s390x"
supported="Generic"
depends="linux-main-modules-zfs-PKGVER-ABINUM-generic [amd64 arm64]"
""",
    "debian.master/control.d/vars.generic-64k": 'arch="arm64"\nsupported="Generic 64K"\n',
    "debian.master/control.d/flavour-control.stub": "Package: linux-modules-FLAVOUR\n",
    "debian.master/control.stub.in": """\
Source: SRCPKGNAME
Vcs-Git: git://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux/+git/=SERIES=

Package: SRCPKGNAME-headers
Architecture: all

Package: SRCPKGNAME-tools
Architecture: amd64 arm64 s390x

Package: SRCPKGNAME-cloud-tools
Architecture: amd64
""",
    "debian.master/rules.d/amd64.mk": "build_arch\t= x86\nflavours\t= generic\n",
    "debian.master/rules.d/arm64.mk": "flavours\t= generic generic-64k\n",
    "debian.master/rules.d/s390x.mk": "flavours\t= generic\n",
    "debian.master/rules.d/i386.mk": "flavours\t= generic\n",
    "debian.master/rules.d/x32.mk": "flavours\t= \n",
    "debian.master/rules.d/hooks.mk": "do_something = true\n",
}

META = {
    "debian/changelog": CHANGELOG.replace("SOURCE", "linux-meta").replace("-61", ".61"),
    "debian/rules": "x = /lib/modules/$(V)-generic/kernel\n",
    "debian/control.common": """\
Build-Depends-Arch: linux-headers-@V@-generic,
Vcs-Git: git://git.launchpad.net/~ubuntu-kernel/ubuntu/+source/linux-meta/+git/@SERIES@
""",
    "debian/control.d/virtual": "Package: linux-virtual\nArchitecture: amd64\n",
    "debian/control.d/generic": """\
Package: linux-image-generic${variant:suffix}
Architecture: amd64 arm64 s390x
Depends: linux-image-${abi}-generic, amd64-microcode [amd64]
Description: Generic Linux kernel image

Package: linux-cloud-tools-generic${variant:suffix}
Architecture: amd64
Depends: linux-cloud-tools-${abi}-generic

Package: linux-lowlatency${variant:suffix}
Architecture: amd64
Depends: linux-image-generic${variant:suffix}
""",
    "debian/control.d/generic-64k": """\
Package: linux-image-generic-64k${variant:suffix}
Architecture: arm64
Depends: linux-image-${abi}-generic-64k
""",
}

SIGNED = {
    "debian/changelog": CHANGELOG.replace("SOURCE", "linux-signed"),
    "debian/tracking-bug": "1234 2026.12.28-1\n",
    "debian/package.config": """\
sign amd64 efi vmlinuz generic
sign arm64 efi vmlinuz generic-64k --fallback
sign s390x sipl vmlinuz generic
""",
}

MODULES = {
    "debian/changelog": CHANGELOG.replace("SOURCE", "linux-restricted-modules"),
    "debian/package.config": """\
build generic amd64 arm64 s390x
build generic-64k arm64
option desktop

# transitionals:
transitional\t580\tgeneric-hwe-24.04\tgeneric-hwe-26.04\tamd64 arm64
""",
}


def git(*args, cwd):
    result = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return result.stdout.strip()


@pytest.fixture(autouse=True)
def identity(tmp_path, monkeypatch):
    config = tmp_path / "gitconfig"
    config.write_text("[user]\n  name = Some One\n  email = some@example.com\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.delenv("DEBFULLNAME", raising=False)
    monkeypatch.delenv("DEBEMAIL", raising=False)


def make_repository(path, files):
    for name, text in files.items():
        file = path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
    git("init", cwd=path)
    git("add", "--all", cwd=path)
    git("commit", "-m", "import", cwd=path)
    return path


def plan_for(tree, name="linux-foo", flavours=None, arches=None, parent="linux"):
    return make_plan(
        tree,
        parent=parent,
        name=name,
        version="26.04",
        codename="resolute",
        repository=["git://example.com/linux", "master-next"],
        flavours=flavours,
        arches=arches,
    )


@pytest.fixture
def tree(tmp_path):
    return make_repository(tmp_path / "linux", KERNEL)


def convert_kernel(tree, **options):
    plan = plan_for(tree, **options)
    convert(tree, "linux", plan.name, f"{URL}/{plan.name}/+git/resolute", plan)
    return tree / plan.directory


def convert_dependent(tree, tmp_path, package_type, files, **options):
    path = make_repository(tmp_path / package_type, files)
    package = f"linux-{package_type}-foo"
    convert(
        path, package_type, package, f"{URL}/{package}/+git/resolute", plan_for(tree, **options)
    )
    assert git("status", "--short", cwd=path) == ""
    return path / "debian"


def test_kernel(tree):
    new = convert_kernel(tree)
    assert git("status", "--short", cwd=tree) == ""
    assert (tree / "debian/debian.env").read_text() == "DEBIAN=debian.foo\n"
    assert sorted(str(p.relative_to(new)) for p in new.rglob("*") if p.is_file()) == [
        "changelog",
        "config/annotations",
        "control.d/flavour-control.stub",
        "control.d/vars.foo",
        "control.d/vars.foo-64k",
        "control.stub.in",
        "etc/update.conf",
        "rules.d/amd64.mk",
        "rules.d/arm64.mk",
        "rules.d/hooks.mk",
        "rules.d/s390x.mk",
        "tracking-bug",
        "variants",
    ]
    assert (
        (new / "control.d/vars.foo").read_text()
        == """\
arch="amd64 arm64 s390x"
supported="Generic"
depends="linux-main-modules-zfs-PKGVER-ABINUM-foo [amd64 arm64]"
"""
    )
    assert (new / "rules.d/arm64.mk").read_text() == "flavours\t= foo foo-64k\n"
    assert f"Vcs-Git: {URL}/linux-foo/+git/=SERIES=\n" in (new / "control.stub.in").read_text()
    assert (new / "variants").read_text() == "--\n"
    assert (new / "tracking-bug").read_text().startswith("- d20")
    assert (
        (new / "etc/update.conf")
        .read_text()
        .endswith("""\
RELEASE_REPO=git://example.com/linux
SOURCE_RELEASE_BRANCH=master-next
DEBIAN_MASTER=debian.master
""")
    )
    readme = (tree / "Ubuntu.md").read_text()
    assert readme.startswith("Name:    linux-foo\nVersion: 7.0.0\nSeries:  26.04 (resolute)\n")
    assert "flavours: foo, foo-64k." in readme


def test_changelog_and_commit(tree, monkeypatch):
    monkeypatch.setenv("DEBEMAIL", "debian@example.com")
    text = (convert_kernel(tree) / "changelog").read_text()
    assert text.startswith("linux-foo (7.0.0-1000.0) resolute; urgency=medium\n\n  * Initial")
    assert "\n -- Some One <debian@example.com>  " in text
    assert text.endswith(KERNEL["debian.master/changelog"])
    assert (
        git("log", "-1", "--format=%an %ae%n%B", cwd=tree)
        == """\
Some One debian@example.com
UBUNTU: [Packaging] Start linux-foo from linux 7.0.0-61.61

Ignore: yes
Signed-off-by: Some One <debian@example.com>"""
    )


def test_annotations(tree):
    # The configuration of the main kernel is found through FLAVOUR_DEP.
    assert (
        (convert_kernel(tree) / "config/annotations").read_text()
        == """\
# Menu: HEADER
# FORMAT: 4
# ARCH: amd64 arm64 s390x
# FLAVOUR: amd64-foo arm64-foo arm64-foo-64k s390x-foo
# FLAVOUR_DEP: {'amd64-foo': 'amd64-generic', 'arm64-foo': 'arm64-generic', \
'arm64-foo-64k': 'arm64-generic-64k', 's390x-foo': 's390x-generic'}

include "../../debian.master/config/annotations"
"""
    )


def test_annotations_of_a_derivative(tmp_path):
    files = {k.replace("debian.master", "debian.aws"): v for k, v in KERNEL.items()}
    files["debian/debian.env"] = "DEBIAN=debian.aws\n"
    files["debian.aws/config/annotations"] = """\
# ARCH: arm64
# FLAVOUR: arm64-generic arm64-generic-64k
# FLAVOUR_DEP: {'arm64-generic-64k': 'arm64-other-64k'}

include "../../debian.master/config/annotations"

CONFIG_A                                        policy<{'arm64': 'y', 'arm64-generic-64k': 'n'}>
CONFIG_B                                        policy<{'arm64': 'y'}>
"""
    tree = make_repository(tmp_path / "aws", files)
    new = convert_kernel(tree, parent="linux-aws", arches=["arm64"])
    text = (new / "config/annotations").read_text()
    # Settings for the flavours of the parent would not be found, so they are repeated.
    assert text.endswith("""\
# FLAVOUR_DEP: {'arm64-foo': 'arm64-generic', 'arm64-foo-64k': 'arm64-other-64k'}

include "../../debian.aws/config/annotations"

CONFIG_A                                        policy<{'arm64-foo-64k': 'n'}>
CONFIG_A                                        note<'same as linux-aws'>
""")
    assert "DEBIAN_MASTER=debian.aws\n" in (new / "etc/update.conf").read_text()


def test_fewer_architectures(tree, tmp_path):
    new = convert_kernel(tree, arches=["arm64"])
    assert sorted(p.name for p in (new / "rules.d").iterdir()) == ["arm64.mk", "hooks.mk"]
    assert (new / "control.d/vars.foo").read_text().startswith('arch="arm64"\n')
    stub = (new / "control.stub.in").read_text()
    assert "SRCPKGNAME-headers\nArchitecture: all\n" in stub
    assert "SRCPKGNAME-tools\nArchitecture: arm64\n" in stub
    assert "cloud-tools" not in stub


def test_fewer_flavours(tree, tmp_path):
    parent = make_repository(tmp_path / "parent", KERNEL)
    new = convert_kernel(tree, flavours=["generic-64k"])
    assert [p.name for p in new.glob("control.d/vars.*")] == ["vars.foo-64k"]
    assert [p.name for p in new.glob("rules.d/arm64.mk")] == ["arm64.mk"]
    assert not (new / "rules.d/amd64.mk").exists()
    meta = convert_dependent(parent, tmp_path, "meta", META, flavours=["generic-64k"])
    assert [p.name for p in (meta / "control.d").iterdir()] == ["foo-64k"]
    # The build needs some flavour.
    assert "linux-headers-@V@-foo-64k," in (meta / "control.common").read_text()
    assert "$(V)-foo-64k/kernel" in (meta / "rules").read_text()


def test_meta(tree, tmp_path):
    new = convert_dependent(tree, tmp_path, "meta", META, arches=["arm64", "amd64"])
    assert sorted(p.name for p in (new / "control.d").iterdir()) == ["foo", "foo-64k"]
    assert (
        (new / "control.d/foo").read_text()
        == """\
Package: linux-image-foo${variant:suffix}
Architecture: amd64 arm64
Depends: linux-image-${abi}-foo, amd64-microcode [amd64]
Description: Generic Linux kernel image

Package: linux-cloud-tools-foo${variant:suffix}
Architecture: amd64
Depends: linux-cloud-tools-${abi}-foo
"""
    )
    assert (
        (new / "control.common").read_text()
        == f"""\
Build-Depends-Arch: linux-headers-@V@-foo,
Vcs-Git: {URL}/linux-meta-foo/+git/@SERIES@
"""
    )
    assert (new / "changelog").read_text().startswith("linux-meta-foo (7.0.0.1000.0) resolute;")
    assert not (new / "tracking-bug").exists()


def test_signed_and_modules(tree, tmp_path):
    options = {"arches": ["amd64", "arm64"]}
    signed = convert_dependent(tree, tmp_path, "signed", SIGNED, **options)
    assert (
        (signed / "package.config").read_text()
        == """\
sign amd64 efi vmlinuz foo
sign arm64 efi vmlinuz foo-64k --fallback
"""
    )
    assert (signed / "tracking-bug").read_text().startswith("- d20")
    modules = convert_dependent(tree, tmp_path, "lrm", MODULES, **options)
    assert (
        (modules / "package.config").read_text()
        == """\
build foo amd64 arm64
build foo-64k arm64
option desktop
"""
    )


@pytest.mark.parametrize(
    ("name", "flavours"),
    [
        ("linux-foo-7.3", ["foo", "foo-64k"]),
        ("linux-foo-bar", ["foo-bar", "foo-bar-64k"]),
    ],
)
def test_flavour_names(tree, name, flavours):
    assert list(plan_for(tree, name=name).flavours.values()) == flavours


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"flavours": ["aws"]}, 'cannot find flavour "aws" in linux: it has generic, generic-64k'),
        ({"arches": ["arm"]}, 'cannot find architecture "arm" in linux: it has amd64,'),
        ({"arches": ["s390x"], "flavours": ["generic-64k"]}, "none of the flavours are for s390x"),
        ({"name": "linux-master"}, "linux already has a debian.master"),
    ],
)
def test_impossible_plans(tree, options, message):
    with pytest.raises(CktError, match=message):
        plan_for(tree, **options)
