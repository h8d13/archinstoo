from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from archinstoo.lib.disk import device_handler as dh
from archinstoo.lib.disk.luks import Luks2

if TYPE_CHECKING:
	from pathlib import Path


@pytest.mark.parametrize('lvm2', [True, False])
def test_wipe_dev(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lvm2: bool) -> None:
	# files for devices: opened for writing they end up empty
	disk, part = tmp_path / 'vda', tmp_path / 'vda2'
	for path in (disk, part):
		path.write_bytes(b'data')
	ran: list[str] = []

	def command(cmd: str) -> bytes:
		ran.append(cmd)
		return b'  vg0 /dev/vda\n  hostvg /dev/sdz9\n'

	monkeypatch.setattr(dh, 'SysCommand', command)
	monkeypatch.setattr(dh, 'which', lambda name: name if lvm2 else None)
	monkeypatch.setattr(Luks2, 'is_luks', lambda _: False)
	device = SimpleNamespace(
		device_info=SimpleNamespace(path=disk),
		partition_infos=[SimpleNamespace(path=part)],
	)

	dh.DeviceHandler.__new__(dh.DeviceHandler).wipe_dev(device)  # type: ignore[arg-type]

	# the VG goes first: wipefs erases the PV label pvs finds it by, and its
	# LV would be force-removed while active. lvm2 is an optdepend: without it
	# a plain disk still has to wipe
	teardown = ['pvs --noheadings -o vg_name,pv_name', 'vgchange -an vg0']
	assert ran == [*(teardown if lvm2 else []), f'wipefs --all --force {part}']
	for path in (disk, part):
		assert path.read_bytes() == b''
