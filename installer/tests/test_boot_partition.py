from pathlib import Path

import pytest

from archinstoo.lib.bootloader.install import refind_kernel_dir
from archinstoo.lib.models.device import (
	FilesystemType,
	ModificationStatus,
	PartitionFlag,
	PartitionModification,
	PartitionType,
	SectorSize,
	Size,
	SubvolumeModification,
	Unit,
	has_separate_boot,
)

SECTOR = SectorSize(512, Unit.B)


def _part(
	mountpoint: str, dev_path: str, flags: list[PartitionFlag]
) -> PartitionModification:
	return PartitionModification(
		status=ModificationStatus.CREATE,
		type=PartitionType.PRIMARY,
		start=Size(1, Unit.MiB, SECTOR),
		length=Size(1, Unit.GiB, SECTOR),
		mountpoint=Path(mountpoint),
		fs_type=FilesystemType.FAT32,
		flags=flags,
		dev_path=Path(dev_path),
	)


ESP_BOOT = ('/boot', '/dev/vda1', [PartitionFlag.ESP, PartitionFlag.BOOT])
SEPARATE_BOOT = ('/boot', '/dev/vda2', [PartitionFlag.BOOT])


def test_has_separate_boot_before_partitioning() -> None:
	# every dev_path is still None then: only which object it is tells a
	# separate /boot from the ESP standing in for it
	esp, boot = _part(*ESP_BOOT), _part(*SEPARATE_BOOT)
	esp.dev_path = boot.dev_path = None

	assert has_separate_boot(boot, esp) is True
	assert has_separate_boot(esp, esp) is False
	assert has_separate_boot(boot, None) is False


DEFAULT_SUBVOLS = [
	('@', '/'),
	('@home', '/home'),
	('@log', '/var/log'),
	('@pkg', '/var/cache/pacman/pkg'),
]


def _btrfs_root(subvols: list[tuple[str, str]] | None) -> PartitionModification:
	part = PartitionModification(
		status=ModificationStatus.CREATE,
		type=PartitionType.PRIMARY,
		start=Size(1, Unit.MiB, SECTOR),
		length=Size(8, Unit.GiB, SECTOR),
		mountpoint=Path('/'),
		fs_type=FilesystemType.BTRFS,
		flags=[],
		dev_path=Path('/dev/vda2'),
	)
	if subvols is not None:
		part.btrfs_subvols = [
			SubvolumeModification(Path(name), Path(mp))
			for name, mp in subvols
		]
	return part


@pytest.mark.parametrize(
	('boot_on_root', 'subvols', 'pinned', 'expected'),
	[
		# ESP at /boot or a separate /boot partition: kernels at the top
		(False, DEFAULT_SUBVOLS, True, '\\'),
		(False, None, True, '\\'),
		# btrfs root, no default subvolume is ever set, so @ is in the path:
		# what a real refind + ESP-at-/efi + btrfs install wrote
		(True, DEFAULT_SUBVOLS, True, '@\\boot\\'),
		(True, [('@root', '/'), ('@home', '/home')], True, '@root\\boot\\'),
		# snapper rollback: @ is the btrfs default, which refind's driver opens
		(True, DEFAULT_SUBVOLS, False, '\\boot\\'),
		# btrfs with nothing mounted at /, and non-btrfs roots
		(True, [('@home', '/home')], True, '\\boot\\'),
		(True, None, True, '\\boot\\'),
	],
)
def test_refind_kernel_dir(
	boot_on_root: bool,
	subvols: list[tuple[str, str]] | None,
	pinned: bool,
	expected: str,
) -> None:
	kernel_dir = refind_kernel_dir(
		_btrfs_root(subvols), boot_on_root=boot_on_root, pinned=pinned
	)
	assert kernel_dir == expected
