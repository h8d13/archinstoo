from pathlib import Path

import pytest

from archinstoo.lib import hardware
from archinstoo.lib.bootloader.validation import validate_bootloader
from archinstoo.lib.models.bootloader import Bootloader, BootloaderConfiguration
from archinstoo.lib.models.device import (
	DeviceModification,
	DiskEncryption,
	DiskLayoutConfiguration,
	DiskLayoutType,
	EncryptionType,
	FilesystemType,
	LvmConfiguration,
	LvmLayoutType,
	LvmVolume,
	LvmVolumeGroup,
	ModificationStatus,
	PartitionFlag,
	PartitionModification,
	PartitionTable,
	PartitionType,
	SectorSize,
	Size,
	SubvolumeModification,
	Unit,
)

SECTOR = SectorSize(512, Unit.B)


@pytest.fixture(autouse=True)
def _uefi_host(monkeypatch: pytest.MonkeyPatch) -> None:
	# the validator asks the live system whether it is UEFI; pin it so these
	# cases do not depend on the machine running the suite
	monkeypatch.setattr(hardware.SysInfo, 'has_uefi', staticmethod(lambda: True))


def _part(
	mountpoint: str | None,
	dev_path: str,
	fs: FilesystemType | None,
	flags: list[PartitionFlag],
	*,
	subvols: bool = False,
) -> PartitionModification:
	part = PartitionModification(
		status=ModificationStatus.CREATE,
		type=PartitionType.PRIMARY,
		start=Size(1, Unit.MiB, SECTOR),
		length=Size(1, Unit.GiB, SECTOR),
		mountpoint=Path(mountpoint) if mountpoint else None,
		fs_type=fs,
		flags=flags,
		dev_path=Path(dev_path),
	)
	if subvols:
		part.btrfs_subvols = [SubvolumeModification(Path('@'), Path('/'))]
	return part


ESP_EFI = _part('/efi', '/dev/vda1', FilesystemType.FAT32, [PartitionFlag.ESP])
ESP_EXT4 = _part('/efi', '/dev/vda1', FilesystemType.EXT4, [PartitionFlag.ESP])
ESP_BOOT = _part(
	'/boot',
	'/dev/vda1',
	FilesystemType.FAT32,
	[PartitionFlag.ESP, PartitionFlag.BOOT],
)
BOOT_FLAGGED = _part('/boot', '/dev/vda2', FilesystemType.FAT32, [PartitionFlag.BOOT])
BOOT_XBOOTLDR = _part(
	'/boot', '/dev/vda2', FilesystemType.FAT32, [PartitionFlag.XBOOTLDR]
)
BOOT_EXT4 = _part('/boot', '/dev/vda2', FilesystemType.EXT4, [PartitionFlag.XBOOTLDR])
ROOT_BTRFS = _part('/', '/dev/vda3', FilesystemType.BTRFS, [], subvols=True)


def _errors(
	bootloader: Bootloader, parts: list[PartitionModification], *, uki: bool = False
) -> list[str]:
	disk_config = DiskLayoutConfiguration(
		config_type=DiskLayoutType.Manual,
		device_modifications=[
			DeviceModification(device=None, wipe=True, partitions=parts)  # type: ignore[arg-type]
		],
	)
	return validate_bootloader(
		BootloaderConfiguration(bootloader, uki=uki), disk_config, uefi=True
	)


@pytest.mark.parametrize(
	('bootloader', 'parts', 'uki'),
	[
		# row I: the only layout that legitimately gets --boot-path
		(Bootloader.Systemd, [ESP_EFI, BOOT_XBOOTLDR, ROOT_BTRFS], False),
		# row J: a UKI is self-contained on the ESP, bootctl is never told
		# about the boot partition, so the XBOOTLDR rule does not apply
		(Bootloader.Systemd, [ESP_EFI, BOOT_FLAGGED, ROOT_BTRFS], True),
		# the UKI is written to the ESP, firmware never touches /boot
		(Bootloader.Efistub, [ESP_EFI, BOOT_EXT4, ROOT_BTRFS], True),
		# row O: kernels land on the FAT ESP, which is all limine can read
		(Bootloader.Limine, [ESP_BOOT, ROOT_BTRFS], False),
		# row M
		(Bootloader.Limine, [ESP_EFI, BOOT_XBOOTLDR, ROOT_BTRFS], False),
		(Bootloader.Limine, [ESP_EFI, ROOT_BTRFS], True),
		# rows A/D/E: grub reads btrfs, so /boot staying in @ is fine
		(Bootloader.Grub, [ESP_EFI, ROOT_BTRFS], False),
	],
)
def test_uefi_layout_accepted(
	bootloader: Bootloader, parts: list[PartitionModification], uki: bool
) -> None:
	assert _errors(bootloader, parts, uki=uki) == []


@pytest.mark.parametrize(
	('bootloader', 'parts', 'error'),
	[
		(
			Bootloader.Grub,
			[ESP_EXT4, ROOT_BTRFS],
			'ESP must be formatted as a FAT filesystem',
		),
		(Bootloader.Grub, [ESP_EFI], 'Root partition not found'),
		(
			Bootloader.Grub,
			[ROOT_BTRFS],
			'EFI system partition (ESP) not found',
		),
		# row K: BOOT sets the ESP type GUID, bootctl demands XBOOTLDR and
		# the install dies after pacstrap
		(
			Bootloader.Systemd,
			[ESP_EFI, BOOT_FLAGGED, ROOT_BTRFS],
			'separate /boot for systemd-boot must be marked XBOOTLDR',
		),
		(
			Bootloader.Systemd,
			[ESP_EFI, BOOT_EXT4, ROOT_BTRFS],
			'systemd-boot requires a FAT /boot partition',
		),
		(
			Bootloader.Systemd,
			[ESP_EFI, ROOT_BTRFS],
			'ESP at /efi requires UKI or a separate XBOOTLDR /boot',
		),
		# firmware loads vmlinuz straight from /boot and only reads FAT
		(
			Bootloader.Efistub,
			[ESP_EFI, BOOT_EXT4, ROOT_BTRFS],
			'Efistub does not support booting with a non-FAT boot',
		),
		# row P: nothing at /boot means the kernels are on btrfs and limine
		# panics at first boot. The previous condition could never fire.
		(
			Bootloader.Limine,
			[ESP_EFI, ROOT_BTRFS],
			'Limine requires kernels on a FAT partition',
		),
	],
)
def test_uefi_layout_rejected(
	bootloader: Bootloader, parts: list[PartitionModification], error: str
) -> None:
	assert any(error in e for e in _errors(bootloader, parts))


@pytest.mark.parametrize('bootloader', list(Bootloader))
def test_encrypted_boot_needs_grub(bootloader: Bootloader) -> None:
	disk_config = DiskLayoutConfiguration(
		config_type=DiskLayoutType.Manual,
		device_modifications=[
			DeviceModification(
				device=None,  # type: ignore[arg-type]
				wipe=True,
				partitions=[ESP_EFI, BOOT_FLAGGED, ROOT_BTRFS],
			)
		],
		disk_encryption=DiskEncryption(
			EncryptionType.LUKS, partitions=[BOOT_FLAGGED, ROOT_BTRFS]
		),
	)
	errors = validate_bootloader(
		BootloaderConfiguration(bootloader), disk_config, uefi=True
	)
	rejected = 'Encrypted /boot is only supported with GRUB' in errors
	assert rejected is (bootloader != Bootloader.Grub)


def test_lvm_root_volume_accepted() -> None:
	# an LVM root is a volume, the partition under it is a bare PV
	pv = _part(None, '/dev/vda2', FilesystemType.EXT4, [])
	root = LvmVolume(
		ModificationStatus.CREATE,
		'root',
		FilesystemType.EXT4,
		Size(10, Unit.GiB, SECTOR),
		Path('/'),
	)
	disk_config = DiskLayoutConfiguration(
		config_type=DiskLayoutType.Manual,
		device_modifications=[
			DeviceModification(
				device=None,  # type: ignore[arg-type]
				wipe=True,
				partitions=[ESP_BOOT, pv],
			)
		],
		lvm_config=LvmConfiguration(
			LvmLayoutType.Default, [LvmVolumeGroup('vg', [pv], [root])]
		),
	)
	assert (
		validate_bootloader(
			BootloaderConfiguration(Bootloader.Systemd),
			disk_config,
			uefi=True,
		)
		== []
	)


# table-vs-firmware pre-flight: these used to surface as a parted
# exception mid-partitioning, after the wipe had started

BIOS_GRUB_PART = _part(None, '/dev/vda1', None, [PartitionFlag.BIOS_GRUB])
BOOT_EXT4_BIOS = _part('/boot', '/dev/vda2', FilesystemType.EXT4, [PartitionFlag.BOOT])
BOOT_FAT_BIOS = _part('/boot', '/dev/vda2', FilesystemType.FAT32, [PartitionFlag.BOOT])
ROOT_EXT4 = _part('/', '/dev/vda3', FilesystemType.EXT4, [])
SWAP = _part(None, '/dev/vda4', FilesystemType.LINUX_SWAP, [])


def _bios_errors(
	bootloader: Bootloader,
	parts: list[PartitionModification],
	table: PartitionTable | None,
) -> list[str]:
	disk_config = DiskLayoutConfiguration(
		config_type=DiskLayoutType.Manual,
		device_modifications=[
			DeviceModification(
				device=None,  # type: ignore[arg-type]
				wipe=True,
				partitions=parts,
				partition_table=table,
			)
		],
	)
	return validate_bootloader(
		BootloaderConfiguration(bootloader, uki=False), disk_config, uefi=False
	)


@pytest.mark.parametrize(
	('bootloader', 'parts', 'table'),
	[
		(
			Bootloader.Grub,
			[BIOS_GRUB_PART, BOOT_EXT4_BIOS, ROOT_EXT4],
			PartitionTable.GPT,
		),
		(Bootloader.Limine, [BOOT_FAT_BIOS, ROOT_EXT4], PartitionTable.MBR),
		(Bootloader.Grub, [BOOT_EXT4_BIOS, ROOT_EXT4], PartitionTable.MBR),
		# the three partition limit is msdos only
		(
			Bootloader.Grub,
			[BIOS_GRUB_PART, BOOT_EXT4_BIOS, ROOT_EXT4, SWAP],
			PartitionTable.GPT,
		),
	],
)
def test_bios_layout_accepted(
	bootloader: Bootloader,
	parts: list[PartitionModification],
	table: PartitionTable,
) -> None:
	assert _bios_errors(bootloader, parts, table) == []


@pytest.mark.parametrize(
	('bootloader', 'parts', 'table', 'error'),
	[
		(
			Bootloader.Grub,
			[BIOS_GRUB_PART, BOOT_EXT4_BIOS, ROOT_EXT4],
			PartitionTable.MBR,
			'bios_grub flag requires a GPT partition table',
		),
		# no explicit table: BIOS host defaults to msdos, same parted crash
		(
			Bootloader.Grub,
			[BIOS_GRUB_PART, BOOT_EXT4_BIOS, ROOT_EXT4],
			None,
			'bios_grub flag requires a GPT partition table',
		),
		(
			Bootloader.Grub,
			[BOOT_EXT4_BIOS, ROOT_EXT4],
			PartitionTable.GPT,
			'needs a 1MiB bios_grub partition',
		),
		# limine 12.x fails this at bios-install, a whole install too late
		(
			Bootloader.Limine,
			[BOOT_FAT_BIOS, ROOT_EXT4],
			PartitionTable.GPT,
			'needs a 1MiB bios_grub partition',
		),
		# was only caught in device_handler.partition() after the wipe started
		(
			Bootloader.Grub,
			[BOOT_EXT4_BIOS, ROOT_EXT4, ROOT_EXT4, SWAP],
			PartitionTable.MBR,
			'MBR disks can only have 3 primary partitions',
		),
	],
)
def test_bios_layout_rejected(
	bootloader: Bootloader,
	parts: list[PartitionModification],
	table: PartitionTable | None,
	error: str,
) -> None:
	assert any(error in e for e in _bios_errors(bootloader, parts, table))


@pytest.mark.parametrize(
	('bootstrap', 'hint'),
	[('1', " (the bootstrap root sees only the host's /mnt)"), ('', '')],
)
def test_pre_mount_with_nothing_mounted(
	monkeypatch: pytest.MonkeyPatch, bootstrap: str, hint: str
) -> None:
	# the bootstrap root cannot see a host mount outside /mnt; say so instead of
	# reporting a missing root and ESP
	monkeypatch.setenv('A2_BOOTSTRAP', bootstrap)
	disk = DiskLayoutConfiguration(
		config_type=DiskLayoutType.Pre_mount, mountpoint=Path('/target')
	)
	config = BootloaderConfiguration(bootloader=Bootloader.Systemd)

	assert validate_bootloader(config, disk, uefi=True) == [
		f'Nothing mounted at /target{hint}'
	]
