import json
from typing import TYPE_CHECKING

from archinstoo.lib.args import ArchConfigHandler
from archinstoo.lib.configuration import ConfigStore

if TYPE_CHECKING:
	from pathlib import Path

	import pytest


def test_user_config_roundtrip(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	config_fixture: Path,
) -> None:
	# pinned to absent: a host with a /dev/sda would validate the fixture's
	# partitions against that disk
	monkeypatch.setattr(
		'archinstoo.lib.disk.device_handler.DeviceHandler.get_device',
		lambda self, path: None,
	)
	monkeypatch.setattr('sys.argv', ['archinstoo', '--config', str(config_fixture)])
	saved = tmp_path / 'state' / ConfigStore._USER_CONFIG_FILENAME
	monkeypatch.setattr(
		ConfigStore, '_saved_config_path', classmethod(lambda cls: saved)
	)

	assert ConfigStore(ArchConfigHandler().config).save()

	assert 'password_hash' not in saved.read_text()
	result = json.loads(saved.read_text())
	expected = json.loads(config_fixture.read_text())
	# script follows the command line, disk_config needs the device, the rest
	# gain defaults the fixture leaves out (auth_config loses the hash)
	for key in (
		'script',
		'disk_config',
		'auth_config',
		'bootloader_config',
		'swap',
	):
		del expected[key]
	assert {key: result[key] for key in expected} == expected
