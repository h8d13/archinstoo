# --pretty: the log goes through as it is, the bottom rule counts packages

import io
import subprocess
from typing import TYPE_CHECKING, override

from archinstoo.lib.pm import packages
from archinstoo.lib.tui.log_box import LogBox

if TYPE_CHECKING:
	from pathlib import Path

	import pytest


class _Terminal(io.StringIO):
	@override
	def isatty(self) -> bool:
		return True


def test_counts_each_expected_package_once(monkeypatch: pytest.MonkeyPatch) -> None:
	out = _Terminal()
	monkeypatch.setattr('sys.stdout', out)
	monkeypatch.setenv('TERM', 'linux')
	with LogBox(True, {'bash', 'glibc', 'linux'}):
		# split anywhere, as the pty hands it over
		print('installing gli', end='')
		assert ' 1/3 ' not in out.getvalue()
		print('bc...\r\nInstalling packages: [bash]\r')
		print('installing glibc...\r\ninstalling not-ours...\r')
		assert ' 1/3 ' in out.getvalue()
		assert ' 2/3 ' not in out.getvalue()
		print('installing bash...\r\ninstalling linux...\r')
	assert ' 3/3 ' in out.getvalue()


def test_plain_log_without_a_terminal(
	capsys: pytest.CaptureFixture[str],
) -> None:
	with LogBox(True, {'bash'}):
		print('installing bash...')
	assert capsys.readouterr().out == 'installing bash...\n'


def test_resolves_against_an_empty_local_db(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	ran: list[list[str]] = []

	def pacman(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
		ran.append(cmd)
		code = len(ran) - 1
		return subprocess.CompletedProcess(cmd, code, 'bash\nglibc\n', '')

	monkeypatch.setattr(packages, 'workdir', lambda: tmp_path)
	monkeypatch.setattr(packages, 'live', lambda path: tmp_path / path.name)
	monkeypatch.setattr(subprocess, 'run', pacman)

	assert packages.with_dependencies({'bash', 'plasma'}, ['bash']) == {
		'bash',
		'glibc',
	}
	assert ran[0][-2:] == ['plasma', 'bash']
	assert ran[0][ran[0].index('--dbpath') + 1] == str(tmp_path / 'fresh')
	assert not any((tmp_path / 'fresh/local').iterdir())
	assert (tmp_path / 'fresh/sync').readlink() == tmp_path / 'pacman/sync'
	# a name pacman does not know: no count rather than a wrong one
	assert packages.with_dependencies({'nope'}, []) == set()
