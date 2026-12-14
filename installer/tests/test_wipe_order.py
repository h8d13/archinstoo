# wipefs erases the PV label pvs uses to find the disk's VGs: a VG looked up
# after it is missed and its LV force-removed while active

from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

from archinstoo.lib.disk import device_handler as dh
from archinstoo.lib.disk.luks import Luks2

if TYPE_CHECKING:
	import pytest


def test_vgs_deactivated_before_wipefs(monkeypatch: pytest.MonkeyPatch) -> None:
	calls: list[str] = []
	handler = dh.DeviceHandler.__new__(dh.DeviceHandler)
	monkeypatch.setattr(
		handler, 'lvm_deactivate_vgs_on_device', lambda _: calls.append('vgs')
	)
	monkeypatch.setattr(handler, 'wipefs', lambda p: calls.append(f'wipefs {p}'))
	monkeypatch.setattr(handler, '_wipe', lambda _: None)
	monkeypatch.setattr(Luks2, 'is_luks', lambda _: False)

	part = SimpleNamespace(path=Path('/dev/vda2'))
	disk = SimpleNamespace(
		device_info=SimpleNamespace(path=Path('/dev/vda')),
		partition_infos=[part],
	)
	handler.wipe_dev(disk)  # type: ignore[arg-type]

	assert calls == ['vgs', 'wipefs /dev/vda2']
