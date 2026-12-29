# partition() tears down device-mapper nodes before wiping signatures. It
# used to remove every mapper `dmsetup ls` returned, including the host's
# own root LUKS when installing to a second disk. The scope now comes from
# sysfs slaves, so build a fake /sys/block and check what gets selected.

from pathlib import Path

import pytest

from archinstoo.lib.disk.device_handler import DeviceHandler


def _mapper(sysfs: Path, node: str, name: str, *slaves: str) -> None:
	(sysfs / node / 'dm').mkdir(parents=True)
	(sysfs / node / 'dm' / 'name').write_text(name + '\n')
	for slave in slaves:
		(sysfs / node / 'slaves' / slave).mkdir(parents=True)


def _fake_sysfs(tmp_path: Path) -> Path:
	sysfs = tmp_path / 'block'
	for disk, parts in (
		('vda', ('vda1', 'vda2')),
		('sdb', ('sdb1',)),
		('sda', ('sda1',)),
	):
		for part in parts:
			(sysfs / disk / part).mkdir(parents=True)
	# host root: LUKS on sdb1
	_mapper(sysfs, 'dm-0', 'cryptroot', 'sdb1')
	# target: LUKS on vda2 with an LV stacked on it
	_mapper(sysfs, 'dm-1', 'target-luks', 'vda2')
	_mapper(sysfs, 'dm-2', 'vg-lv', 'dm-1')
	# unrelated: loop-backed mapper
	_mapper(sysfs, 'dm-3', 'loopmap', 'loop0')
	# whole-disk mapper, no partition in between
	_mapper(sysfs, 'dm-4', 'sda-whole', 'sda')
	return sysfs


@pytest.mark.parametrize(
	('disk', 'mappers'),
	[
		('vda', ['vg-lv', 'target-luks']),
		# the host's root LUKS is only in scope when its own disk is the target
		('sdb', ['cryptroot']),
		('sda', ['sda-whole']),
		('sdc', []),
	],
)
def test_only_target_mappers_selected(
	tmp_path: Path, disk: str, mappers: list[str]
) -> None:
	sysfs = _fake_sysfs(tmp_path)
	assert DeviceHandler.dm_names_on_device(Path('/dev') / disk, sysfs) == mappers


# pvs as lvm prints it: VG on a target partition, VG on the target's LUKS
# mapper (LVM on LUKS, missed by the old /dev/vda prefix match), the host's
# VG on its own LUKS, an orphan PV, and a lookalike disk name
_PVS = """\
  tvg   /dev/vda1
  cryptvg /dev/mapper/target-luks
  hostvg /dev/mapper/cryptroot
        /dev/vda2
  othervg /dev/vdaa1
"""


@pytest.mark.parametrize(
	('disk', 'vgs'),
	[('vda', ['tvg', 'cryptvg']), ('sdb', ['hostvg']), ('sdc', [])],
)
def test_only_target_vgs_selected(tmp_path: Path, disk: str, vgs: list[str]) -> None:
	sysfs = _fake_sysfs(tmp_path)
	assert DeviceHandler.vgs_on_device(_PVS, Path('/dev') / disk, sysfs) == vgs


def test_foreign_vgs_are_off_target(tmp_path: Path) -> None:
	sysfs = _fake_sysfs(tmp_path)
	assert DeviceHandler.foreign_vgs(_PVS, [Path('/dev/vda')], sysfs) == {
		'hostvg',
		'othervg',
	}


def test_no_foreign_vgs_when_all_disks_targeted(tmp_path: Path) -> None:
	sysfs = _fake_sysfs(tmp_path)
	disks = [Path('/dev/vda'), Path('/dev/sdb'), Path('/dev/vdaa')]
	(sysfs / 'vdaa' / 'vdaa1').mkdir(parents=True)
	assert DeviceHandler.foreign_vgs(_PVS, disks, sysfs) == set()


def test_foreign_mappers_skip_the_targets(tmp_path: Path) -> None:
	sysfs = _fake_sysfs(tmp_path)
	assert DeviceHandler.foreign_mappers([Path('/dev/vda')], sysfs) == {
		'cryptroot',
		'loopmap',
		'sda-whole',
	}
