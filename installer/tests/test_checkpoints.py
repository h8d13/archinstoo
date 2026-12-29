from pathlib import Path

import pytest

from archinstoo.lib import checkpoints


def _capture(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], list[str]]:
	warned: list[str] = []
	logged: list[str] = []
	monkeypatch.setattr(checkpoints, 'warn', warned.append)
	monkeypatch.setattr(checkpoints, 'log', lambda msg, **_: logged.append(msg))
	return warned, logged


def test_missing_base_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
	warned, logged = _capture(monkeypatch)

	checkpoints.report_outcome(Path('/mnt'), base_done=False)

	assert 'base system was not installed' in warned[0]
	assert not logged


@pytest.mark.parametrize(
	('target', 'closing'),
	[
		('/mnt', 'You may reboot when ready.'),
		('/', 'Changes are live on the running system.'),
	],
)
def test_base_done(monkeypatch: pytest.MonkeyPatch, target: str, closing: str) -> None:
	warned, logged = _capture(monkeypatch)

	checkpoints.report_outcome(Path(target), base_done=True)

	assert not warned
	assert closing in logged[0]
