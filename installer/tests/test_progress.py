# guided lists its steps from the config, --pretty only changes how they show

from functools import partial
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

from archinstoo.lib.args import ArchConfig
from archinstoo.lib.cli import Arguments
from archinstoo.lib.models.bootloader import Bootloader, BootloaderConfiguration
from archinstoo.lib.tui.progress import run_steps
from archinstoo.scripts import guided

if TYPE_CHECKING:
	import pytest


def _labels(config: ArchConfig, skip_fstab: bool = False) -> list[str]:
	args = Arguments(skip_fstab=skip_fstab)
	handler: Any = SimpleNamespace(config=config, args=args)
	steps = guided.install_steps(MagicMock(), handler, MagicMock())
	return [label for label, _run in steps]


def test_steps_follow_the_config(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(guided, 'accessibility_tools_in_use', lambda: False)
	config = ArchConfig(ntp=False)
	config.swap = None
	assert 'Bootloader' not in _labels(config)

	config.bootloader_config = BootloaderConfiguration(Bootloader.Grub)
	config.packages = ['git']
	labels = _labels(config)
	assert labels.index('Bootloader') < labels.index('Additional packages')
	assert labels[-1] == 'Fstab'
	assert 'Fstab' not in _labels(config, skip_fstab=True)


def test_steps_run_in_order_without_a_terminal() -> None:
	# pytest captures stdout: no terminal, so --pretty falls back to the log
	ran: list[str] = []
	run_steps([(n, partial(ran.append, n)) for n in 'abc'], pretty=True)
	assert ran == ['a', 'b', 'c']
