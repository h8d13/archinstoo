from pathlib import Path
from types import SimpleNamespace

import pytest

from archinstoo.lib.disk import utils
from archinstoo.lib.disk.mount import LayoutMounter
from archinstoo.lib.models.device import (
	BootMountOption,
	DiskEncryption,
	DiskLayoutConfiguration,
	DiskLayoutType,
	FilesystemType,
	ModificationStatus,
	PartitionFlag,
	PartitionModification,
	PartitionType,
	SectorSize,
	Size,
	Unit,
	harden_boot_options,
)

HARDENED = ['nodev', 'nosuid', 'noexec']
BOOT_MEDIA = [*HARDENED, 'nosymfollow']
MASKS = ['fmask=0177', 'dmask=0077']


def _part(
	mountpoint: str | None,
	fs_type: FilesystemType,
	flags: list[PartitionFlag] | None = None,
	mount_options: list[str] | None = None,
) -> PartitionModification:
	return PartitionModification(
		status=ModificationStatus.CREATE,
		type=PartitionType.PRIMARY,
		start=Size(1, Unit.MiB, SectorSize.default()),
		length=Size(512, Unit.MiB, SectorSize.default()),
		fs_type=fs_type,
		mountpoint=Path(mountpoint) if mountpoint else None,
		mount_options=mount_options or [],
		flags=flags or [],
	)


@pytest.mark.parametrize(
	('mountpoint', 'fs_type', 'flags', 'expected'),
	[
		('/efi', FilesystemType.FAT32, [PartitionFlag.ESP], BOOT_MEDIA + MASKS),
		(
			'/boot',
			FilesystemType.FAT32,
			[PartitionFlag.XBOOTLDR],
			BOOT_MEDIA + MASKS,
		),
		# XBOOTLDR is not required to be vfat
		('/boot', FilesystemType.EXT4, [PartitionFlag.XBOOTLDR], BOOT_MEDIA),
		# a plain /boot keeps symlinks
		('/boot', FilesystemType.EXT4, [], HARDENED),
	],
	ids=['esp', 'vfat xbootldr', 'ext4 xbootldr', 'plain boot'],
)
def test_boot_partitions_are_hardened(
	mountpoint: str,
	fs_type: FilesystemType,
	flags: list[PartitionFlag],
	expected: list[str],
) -> None:
	assert harden_boot_options(_part(mountpoint, fs_type, flags), []) == expected


def test_root_and_home_untouched() -> None:
	for mountpoint in ('/', '/home'):
		part = _part(mountpoint, FilesystemType.EXT4)
		assert harden_boot_options(part, ['rw']) == ['rw']


@pytest.mark.parametrize(
	'option',
	[
		BootMountOption.dev,
		BootMountOption.suid,
		BootMountOption.exec,
		BootMountOption.symfollow,
	],
)
def test_explicit_opposite_wins(option: BootMountOption) -> None:
	part = _part(
		'/boot', FilesystemType.EXT4, [PartitionFlag.XBOOTLDR], [option.name]
	)
	options = harden_boot_options(part, [option.name])
	assert option.value not in options
	assert option.name in options


def test_no_duplicates_on_preset_options() -> None:
	part = _part(
		'/efi',
		FilesystemType.FAT32,
		[PartitionFlag.ESP],
		['nodev', 'fmask=0177'],
	)
	options = harden_boot_options(part, ['nodev', 'fmask=0177'])
	assert sorted(options) == sorted(BOOT_MEDIA + MASKS)


def test_configured_mask_value_kept() -> None:
	part = _part('/efi', FilesystemType.FAT32, [PartitionFlag.ESP], ['fmask=0022'])
	options = harden_boot_options(part, ['fmask=0022'])
	assert 'fmask=0022' in options
	assert 'fmask=0177' not in options


@pytest.mark.parametrize('encrypted', [False, True])
def test_mount_gets_the_hardened_options(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch, encrypted: bool
) -> None:
	ran: list[list[str]] = []
	monkeypatch.setattr(utils, 'SysCommand', ran.append)
	monkeypatch.setattr(
		utils, 'get_lsblk_info', lambda _: SimpleNamespace(mountpoints=[])
	)
	boot = _part('/boot', FilesystemType.EXT4)
	boot.dev_path = Path('/dev/vda1')
	mapper = Path('/dev/mapper/boot')
	mounter = LayoutMounter(
		tmp_path,
		DiskLayoutConfiguration(DiskLayoutType.Manual),
		DiskEncryption(),
	)

	if encrypted:
		luks = SimpleNamespace(mapper_dev=mapper)
		mounter._mount_luks_partition(boot, luks)  # type: ignore[arg-type]
	else:
		mounter._mount_partition(boot)

	dev = str(mapper if encrypted else boot.dev_path)
	options = ','.join(HARDENED)
	assert ran == [
		['mount', '-o', options, '-t', 'ext4', dev, str(tmp_path / 'boot')]
	]
