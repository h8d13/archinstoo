# umount_all_existing() ran `umount -R /` (then `umount -l /`) when the target
# disk was the one booting the host. https://github.com/archlinux/archinstall/issues/4275

from pathlib import Path
from typing import Any

import pytest

from archinstoo.lib.disk import device_handler as dh
from archinstoo.lib.exceptions import DiskError
from archinstoo.lib.models.device import LsblkInfo


def _node(
	name: str,
	mountpoints: list[str],
	children: list[dict[str, Any]] | None = None,
	kind: str = 'part',
) -> dict[str, Any]:
	return {
		'name': name,
		'path': f'/dev/{name}',
		'type': kind,
		'mountpoints': mountpoints,
		'children': children or [],
	}


# lsblk /dev/vda on the dev VM booted from its own LUKS install
HOST_DISK = _node(
	'vda', [], [_node('vda1', ['/boot']), _node('vda2', [], [_node('root', ['/'])])]
)
# a data disk the host has mounted but does not run from
DATA_DISK = _node('vdb', [], [_node('vdb1', ['/mnt/data', '/srv'])])


def test_data_disk_holds_no_host_or_stacked_mounts() -> None:
	assert dh.host_mounts(LsblkInfo.from_dict(DATA_DISK)) == []
	assert dh.stacked_mounts(LsblkInfo.from_dict(DATA_DISK)) == []


def test_umount_all_existing_refuses_host_disk(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(
		dh, 'get_lsblk_info', lambda path: LsblkInfo.from_dict(HOST_DISK)
	)
	handler = dh.DeviceHandler.__new__(dh.DeviceHandler)
	# / sits on the mapper, not on the partition
	with pytest.raises(DiskError, match=r'running system \(/boot, /\)'):
		handler.umount_all_existing(Path('/dev/vda'))


# the old install's root mounted on /mnt from the ISO, LUKS on LVM: the LV
# and the crypt above it are mounted, the partitions and the bare LV are not
STACKED_DISK = _node(
	'vda',
	[],
	[
		_node('vda1', ['/mnt/boot']),
		_node(
			'vda2',
			[],
			[
				_node(
					'vg-root',
					[],
					[_node('old-root', ['/mnt'], kind='crypt')],
					kind='lvm',
				),
				_node('vg-home', ['/mnt/home'], kind='lvm'),
			],
		),
	],
)


def test_stacked_mounts_lists_mapper_mounts_only() -> None:
	assert dh.stacked_mounts(LsblkInfo.from_dict(STACKED_DISK)) == [
		Path('/dev/old-root'),
		Path('/dev/vg-home'),
	]
