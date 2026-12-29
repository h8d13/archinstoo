# _prepare syncs the db and fetches deps before argparse exists. On an Arch
# host (H2T) that pair is a partial upgrade of the user's own system, so it
# must not run there; --script bootstrap installs them into its root itself.

import re
from pathlib import Path

import pytest

import archinstoo
from archinstoo import deps
from archinstoo.lib.exceptions import SysCallError
from archinstoo.lib.pm.pacman import Pacman
from archinstoo.lib.utils.env import Env
from archinstoo.lib.utils.host import Host

# conftest pins tests off the Arch host, this is the real check
_ARCH_HOST = Host.__dict__['running_from_arch_host']


@pytest.mark.parametrize(
	('distro_id', 'on_iso', 'bootstrap', 'arch_host'),
	[
		('arch', False, False, True),
		# Arch Linux ARM, per PKGBUILDs core/filesystem/os-release
		('archarm', False, False, True),
		('arch', True, False, False),
		('arch', False, True, False),
		('debian', False, False, False),
		# no os-release
		('', False, False, False),
	],
)
def test_arch_host(
	monkeypatch: pytest.MonkeyPatch,
	distro_id: str,
	on_iso: bool,
	bootstrap: bool,
	arch_host: bool,
) -> None:
	monkeypatch.setattr(
		'platform.freedesktop_os_release', lambda: {'ID': distro_id}
	)
	monkeypatch.setattr(Host, 'running_from_host', staticmethod(lambda: not on_iso))
	monkeypatch.setattr(
		Host, 'running_from_bootstrap', staticmethod(lambda: bootstrap)
	)
	monkeypatch.setattr(Host, 'running_from_arch_host', _ARCH_HOST)

	assert Host.running_from_arch_host() is arch_host


@pytest.mark.parametrize(
	('arch_host', 'bootstrap', 'synced'),
	[(True, False, False), (False, True, False), (False, False, True)],
)
def test_prepare_skips_pacman_on_arch_host(
	monkeypatch: pytest.MonkeyPatch,
	arch_host: bool,
	bootstrap: bool,
	synced: bool,
) -> None:
	calls: list[str] = []
	monkeypatch.setattr('sys.argv', ['archinstoo'])
	# not delenv: on an unset name that restores nothing, and _fetch_deps sets it
	monkeypatch.setenv('A2_DEPS_FETCHED', '')
	monkeypatch.setattr(archinstoo, 'is_root', lambda: True)
	monkeypatch.setattr(archinstoo, '_log_env_info', lambda: None)
	monkeypatch.setattr(archinstoo, '_check_online', lambda: 0)
	monkeypatch.setattr(
		Host, 'running_from_arch_host', staticmethod(lambda: arch_host)
	)
	monkeypatch.setattr(Host, 'running_from_foreign', staticmethod(lambda: False))
	monkeypatch.setattr(
		Host, 'running_from_bootstrap', staticmethod(lambda: bootstrap)
	)
	monkeypatch.setattr(
		Pacman, 'run', staticmethod(lambda args, **_: calls.append(args))
	)

	assert archinstoo._prepare(offline=False) == 0
	assert ('-Syy' in calls) is synced
	# the host still gets a read-only -T; only -S would touch it
	asked = next(call for call in calls if call.startswith('-T')).split()
	assert set(deps.BASE) <= set(asked)
	# Arch host/ISO ship the disk tools; --script bootstrap
	# installs both into its root
	assert set(deps.DISK) & set(asked) == (set(deps.DISK) if bootstrap else set())
	assert not any(call.startswith('-S ') for call in calls)


def _deptest_exits(monkeypatch: pytest.MonkeyPatch, code: int, log: bytes) -> None:
	def run(args: str, **_: object) -> None:
		if code:
			raise SysCallError(f'pacman {args}', code, worker_log=log)

	monkeypatch.setattr(Pacman, 'run', staticmethod(run))


@pytest.mark.parametrize(
	('code', 'log', 'missing'),
	[
		# e.g. git covered by a provides
		(0, b'', []),
		# 127: pacman names what is unsatisfied, pty noise is dropped
		(127, b'warning: noise\r\nlvm2\r\ngit\r\n', ['lvm2', 'git']),
		(127, b'warning: whatever\ngit\n', ['git']),
		# any other exit: pacman itself failed, nothing known about the deps
		(1, b'error: config file could not be read\r\n', None),
		# 127 naming nothing we asked about: unreadable, not satisfied
		(127, b'\r\n', None),
	],
)
def test_missing_deps_exit_codes(
	monkeypatch: pytest.MonkeyPatch,
	code: int,
	log: bytes,
	missing: list[str] | None,
) -> None:
	_deptest_exits(monkeypatch, code, log)
	depends = ('git', 'lvm2', 'pacman')

	if missing is None:
		with pytest.raises(SysCallError):
			archinstoo._missing_deps(depends)
	else:
		assert archinstoo._missing_deps(depends) == missing


def test_bootstrap_fails_on_broken_deptest(monkeypatch: pytest.MonkeyPatch) -> None:
	# a failed -T used to read as "satisfied" and mark deps fetched
	_deptest_exits(monkeypatch, 1, b'error: failed to initialize alpm library\r\n')
	monkeypatch.delenv('A2_DEPS_FETCHED', raising=False)

	assert archinstoo._fetch_deps() == 1
	assert not Env.has_value('A2_DEPS_FETCHED')


def test_arch_host_missing_deps_stops(monkeypatch: pytest.MonkeyPatch) -> None:
	# reported, never fetched: the host's own pacman owns its packages
	_deptest_exits(
		monkeypatch,
		127,
		b'arch-install-scripts\r\npython-pyparted\r\ndosfstools\r\n',
	)

	assert archinstoo._ensure_host_deps() == 1


@pytest.mark.parametrize(
	('pkgbuild', 'expected'),
	[
		# dev PKGBUILD: what _ensure_host_deps checks on an H2T host
		('PKGBUILD', deps.BASE),
		# release PKGBUILD: every disk tool too, same as the
		# bootstrap root fetches
		('installer/PKGBUILD', deps.BASE + deps.DISK),
	],
)
def test_depends_match_pkgbuild(pkgbuild: str, expected: tuple[str, ...]) -> None:
	# python itself is already running by the time either list is checked
	text = (Path(__file__).parents[2] / pkgbuild).read_text()
	block = re.search(r'^depends=\((.*?)^\)', text, re.MULTILINE | re.DOTALL)
	assert block
	depends = set(re.findall(r"'([^']+)'", block.group(1))) - {'python'}

	assert depends == set(expected)
