# snapper rollback boots the btrfs default subvolume: only the loaders that
# leave the root unpinned get it. GRUB pins it in grub.cfg itself, so a UKI it
# boots must keep rootflags or it would land on the top level

from pathlib import Path
from types import SimpleNamespace

import pytest

from archinstoo.lib.bootloader.install import BootloaderInstaller
from archinstoo.lib.hardware import SysInfo
from archinstoo.lib.models.bootloader import Bootloader
from archinstoo.lib.models.device import (
	BtrfsOptions,
	DeviceModification,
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
	SnapshotConfig,
	SnapshotType,
	SubvolumeModification,
	Unit,
)

SECTOR = SectorSize(512, Unit.B)


def _root() -> PartitionModification:
	root = PartitionModification(
		status=ModificationStatus.CREATE,
		type=PartitionType.PRIMARY,
		start=Size(1, Unit.MiB, SECTOR),
		length=Size(1, Unit.GiB, SECTOR),
		mountpoint=None,
		fs_type=FilesystemType.BTRFS,
		dev_path=Path('/dev/vda2'),
		partuuid='abcd-part',
	)
	root.btrfs_subvols = [SubvolumeModification(Path('@'), Path('/'))]
	return root


def _config(
	snapshot: SnapshotType | None,
	config_type: DiskLayoutType = DiskLayoutType.Default,
) -> DiskLayoutConfiguration:
	return DiskLayoutConfiguration(
		config_type=config_type,
		device_modifications=[
			DeviceModification(device=None, wipe=True, partitions=[_root()])  # type: ignore[arg-type]
		],
		btrfs_options=BtrfsOptions(
			SnapshotConfig(snapshot) if snapshot else None
		),
	)


@pytest.mark.parametrize(
	('snapshot', 'bootloader', 'expected'),
	[
		(SnapshotType.Snapper, Bootloader.Systemd, True),
		(SnapshotType.Snapper, Bootloader.Efistub, True),
		(SnapshotType.Snapper, Bootloader.Limine, True),
		(SnapshotType.Snapper, Bootloader.Grub, False),
		(SnapshotType.Snapper, Bootloader.Refind, True),
		(SnapshotType.Snapper, None, False),
		(SnapshotType.Timeshift, Bootloader.Systemd, False),
		(None, Bootloader.Systemd, False),
	],
)
def test_snapper_rollback_only_where_root_is_unpinned(
	snapshot: SnapshotType | None, bootloader: Bootloader | None, expected: bool
) -> None:
	assert _config(snapshot).snapper_rollback(bootloader) is expected


@pytest.mark.parametrize(
	'config_type', [DiskLayoutType.Manual, DiskLayoutType.Pre_mount]
)
def test_no_snapshots_off_the_default_layout(config_type: DiskLayoutType) -> None:
	# @ at / on a custom layout does not make it the default one
	config = _config(SnapshotType.Snapper, config_type)
	assert not config.offers_snapshots()
	assert not config.snapper_rollback(Bootloader.Systemd)


@pytest.mark.parametrize(
	('snapshot', 'pinned'),
	[(SnapshotType.Snapper, False), (SnapshotType.Timeshift, True), (None, True)],
)
def test_boot_entry_leaves_the_root_unpinned_for_snapper(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	snapshot: SnapshotType | None,
	pinned: bool,
) -> None:
	monkeypatch.setattr(SysInfo, 'has_uefi', staticmethod(lambda: True))
	esp = _root()
	esp.btrfs_subvols = []
	esp.mountpoint = Path('/boot')
	esp.fs_type = FilesystemType.FAT32
	esp.flags = [PartitionFlag.ESP]
	config = _config(snapshot)
	config.device_modifications[0].partitions.append(esp)
	installation = SimpleNamespace(
		target=tmp_path,
		kernels=['linux'],
		pacman=SimpleNamespace(strap=lambda _: None),
		arch_chroot=lambda *_, **__: None,
		mkinitcpio=None,
	)

	BootloaderInstaller(
		installation,  # type: ignore[arg-type]
		config,
		DiskEncryption(),
		[],
		zram_enabled=False,
	).install(Bootloader.Systemd, removable=True)

	entry = (tmp_path / 'boot/loader/entries/arch_linux.conf').read_text()
	rootflags = 'rootflags=subvol=@ ' if pinned else ''
	assert entry.splitlines()[-1] == (
		f'options root=PARTUUID=abcd-part {rootflags}rw rootfstype=btrfs'
	)
