# Drift guard for the version string.
#
# PKGBUILD owns pkgver/pkgrel. _version.py reads them in a checkout and falls
# back to PKGSTAMP, which PKGBUILD build() rewrites via sed for the wheel.
# These tests fail if VERSION stops following PKGBUILD, or if the sed
# expressions stop matching the line they stamp (which would ship a package
# reporting 0.0.0-0).

import re
import subprocess
from pathlib import Path

import pytest

import archinstoo._version
from archinstoo._version import (
	VERSION,
	git_branch,
	git_shash,
	resolve_gitstat,
)

ROOT = Path(__file__).parents[2]
PKGBUILDS = (ROOT / 'PKGBUILD', ROOT / 'installer' / 'PKGBUILD')
VERSION_PY = ROOT / 'installer' / 'archinstoo' / '_version.py'


def _bash(script: str, cwd: Path) -> str:
	return subprocess.run(  # noqa: S603 - fixed argv
		['bash', '-euc', script],  # noqa: S607 - bash from $PATH
		cwd=cwd,
		capture_output=True,
		text=True,
		check=True,
	).stdout


def test_version_comes_from_pkgbuild() -> None:
	# as makepkg reads it
	pkgver = _bash('. ./PKGBUILD; echo "$pkgver-$pkgrel"', ROOT).strip()
	assert VERSION.startswith(f'{pkgver} (')


@pytest.mark.parametrize(
	'pkgbuild', PKGBUILDS, ids=lambda p: p.relative_to(ROOT).as_posix()
)
def test_build_stamps_the_version(tmp_path: Path, pkgbuild: Path) -> None:
	(stamp,) = re.findall(
		r'^\s*(sed -i .* archinstoo/_version\.py)$',
		pkgbuild.read_text(),
		re.MULTILINE,
	)
	source = VERSION_PY.read_text()
	copy = tmp_path / 'archinstoo/_version.py'
	copy.parent.mkdir()
	copy.write_text(source)

	_bash(f'pkgver=9.8.7; pkgrel=6; {stamp}', tmp_path)

	expected = source.replace("PKGSTAMP = '0.0.0-0'", "PKGSTAMP = '9.8.7-6'")
	assert expected != source
	assert copy.read_text() == expected


def test_git_stat_describes_this_tree_not_the_cwd(
	monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
	# the version stamp must describe the source it was built from. running git
	# in the process cwd made an installed archinstoo report whatever repo the
	# user happened to stand in, and DEV outside one
	try:
		branch, shash = git_branch(), git_shash()
	except OSError, subprocess.CalledProcessError:
		pytest.skip('not a git checkout, or git unavailable')

	monkeypatch.chdir(tmp_path)  # tmp_path is not a repo
	assert (git_branch(), git_shash()) == (branch, shash)


def test_no_repo_means_rel_when_installed_dev_in_checkout(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	# git always fails around site-packages, so the fallback IS the installed
	# label: releases were reporting DEV
	def _no_repo() -> str:
		raise subprocess.CalledProcessError(128, 'git')

	monkeypatch.setattr(archinstoo._version, 'git_branch', _no_repo)
	assert resolve_gitstat(has_pkgbuild=False) == 'REL'
	assert resolve_gitstat(has_pkgbuild=True) == 'DEV'
