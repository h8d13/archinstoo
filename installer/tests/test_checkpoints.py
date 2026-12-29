from pathlib import Path

import pytest

from archinstoo.lib import checkpoints


def _capture(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], list[str]]:
	warned: list[str] = []
	logged: list[str] = []
	monkeypatch.setattr(checkpoints, 'warn', warned.append)
	monkeypatch.setattr(checkpoints, 'log', lambda msg, **_: logged.append(msg))
	return warned, logged


def test_unreached_steps_are_named(monkeypatch: pytest.MonkeyPatch) -> None:
	warned, logged = _capture(monkeypatch)

	checkpoints.report_outcome(Path('/mnt'), {'base': False})

	assert ' - base' in warned
	assert not logged


@pytest.mark.parametrize(
	('target', 'closing'),
	[
		('/mnt', 'You may reboot when ready.'),
		('/', 'Changes are live on the running system.'),
	],
)
def test_all_steps_reached(
	monkeypatch: pytest.MonkeyPatch, target: str, closing: str
) -> None:
	warned, logged = _capture(monkeypatch)

	checkpoints.report_outcome(Path(target), {'base': True})

	assert not warned
	assert closing in logged[0]
