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


ESP_EFI = ('/efi', '/dev/vda1', [PartitionFlag.ESP])
ESP_BOOT = ('/boot', '/dev/vda1', [PartitionFlag.ESP, PartitionFlag.BOOT])
SEPARATE_BOOT = ('/boot', '/dev/vda2', [PartitionFlag.BOOT])


def test_has_separate_boot_is_identity() -> None:
	assert has_separate_boot(_part(*SEPARATE_BOOT), _part(*ESP_EFI)) is True
	assert has_separate_boot(_part(*SEPARATE_BOOT), None) is False

	# both getters return elements of one partition list, so the same
	# partition is always the same object; dev_path cannot be used instead
	# because it is still None everywhere before partitioning runs
	esp = _part(*ESP_BOOT)
	assert has_separate_boot(esp, esp) is False
	unpartitioned = PartitionModification(
		status=ModificationStatus.CREATE,
		type=PartitionType.PRIMARY,
		start=Size(1, Unit.MiB, SECTOR),
		length=Size(1, Unit.GiB, SECTOR),
		mountpoint=Path('/boot'),
		fs_type=FilesystemType.FAT32,
		flags=[PartitionFlag.BOOT],
	)
	assert unpartitioned.dev_path is None
	assert has_separate_boot(unpartitioned, esp) is True


def test_obj_id_hash_survives_a_config_round_trip() -> None:
	# __hash__ reads obj_id raw. __post_init__ used to mint a UUID while
	# parse_arg restored the same identity from json as a str, so one
	# partition hashed into two buckets depending on where it came from.
	part = _part(*ESP_EFI)
	restored = _part(*ESP_EFI)
	restored.obj_id = part.obj_id  # what DiskLayoutConfiguration.parse_arg does

	assert isinstance(part.obj_id, str)
	assert part.obj_id == restored.obj_id
	assert hash(part) == hash(restored)
	assert {part: 'luks'}[restored] == 'luks'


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
