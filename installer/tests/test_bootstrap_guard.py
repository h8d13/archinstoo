# Before bootstrap, the script decides whether the running system may be
# touched at all and which half of the deps it gets. A wrong call is silent:
# the script still runs, on a host it should have refused or under-provisioned.

import pytest

import archinstoo
from archinstoo.lib.pm.pacman import Pacman
from archinstoo.lib.utils.host import Host


@pytest.mark.parametrize(
	('argv', 'bootstrap', 'blocked'),
	[
		# running-system script in the throwaway bootstrap root: the case
		# the guard exists for
		(['--script', 'packages'], '1', True),
		# same script where target '/' really is the system, host or ISO
		(['--script', 'packages'], '', False),
		# disk scripts pacstrap a separate target either way
		(['--script', 'guided'], '1', False),
		([], '1', False),
	],
)
def test_bootstrap_blocked(
	monkeypatch: pytest.MonkeyPatch, argv: list[str], bootstrap: str, blocked: bool
) -> None:
	monkeypatch.setenv('A2_BOOTSTRAP', bootstrap)
	monkeypatch.setattr('sys.argv', ['archinstoo', *argv])
	# the first step past the guard, stops the run there
	monkeypatch.setattr(archinstoo, '_prepare', lambda _offline: 99)

	assert archinstoo.run_as_a_module() == (1 if blocked else 99)


@pytest.mark.parametrize('distro_id', ['debian', 'alpine', 'fedora'])
def test_foreign_host_refused(monkeypatch: pytest.MonkeyPatch, distro_id: str) -> None:
	# no pacman config or keyring off Arch: pointed at --script
	# bootstrap, nothing synced
	calls: list[str] = []
	monkeypatch.setattr(
		'platform.freedesktop_os_release', lambda: {'ID': distro_id}
	)
	monkeypatch.setattr(Host, 'running_from_host', staticmethod(lambda: True))
	monkeypatch.setattr(Host, 'running_from_bootstrap', staticmethod(lambda: False))
	monkeypatch.setattr(archinstoo, 'is_root', lambda: True)
	monkeypatch.setattr(archinstoo, '_log_env_info', lambda: None)
	monkeypatch.setattr(
		Pacman, 'run', staticmethod(lambda args, **_: calls.append(args))
	)

	assert archinstoo._prepare(offline=False) == 1
	assert calls == []
