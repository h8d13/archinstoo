from pathlib import Path

import pytest

from archinstoo.lib import hardware
from archinstoo.lib.kernel.initramfs import Initramfs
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
	PartitionModification,
	PartitionType,
	SectorSize,
	Size,
	Unit,
)

SECTOR = SectorSize(512, Unit.B)
# the lines the mkinitcpio package ships, comments and all
STOCK_CONF = """\
# vim:set ft=sh:
MODULES=()
BINARIES=()
FILES=()
#    HOOKS=(base)
HOOKS=(base udev autodetect modconf block filesystems keyboard fsck)
#COMPRESSION="zstd"
"""


def _layout(
	encryption: EncryptionType | None, lvm: bool, raid: bool
) -> DiskLayoutConfiguration:
	part = PartitionModification(
		status=ModificationStatus.CREATE,
		type=PartitionType.PRIMARY,
		start=Size(1, Unit.MiB, SECTOR),
		length=Size(1, Unit.GiB, SECTOR),
		mountpoint=None if lvm else Path('/'),
		fs_type=FilesystemType.EXT4,
		on_raid=raid,
	)
	root = LvmVolume(
		ModificationStatus.CREATE,
		'root',
		FilesystemType.EXT4,
		Size(1, Unit.GiB, SECTOR),
		Path('/'),
	)
	return DiskLayoutConfiguration(
		config_type=DiskLayoutType.Manual,
		device_modifications=[
			DeviceModification(device=None, wipe=True, partitions=[part])  # type: ignore[arg-type]
		],
		lvm_config=LvmConfiguration(
			LvmLayoutType.Default, [LvmVolumeGroup('vg', [part], [root])]
		)
		if lvm
		else None,
		disk_encryption=DiskEncryption(
			encryption, partitions=[part], lvm_volumes=[root]
		)
		if encryption
		else None,
	)


@pytest.mark.parametrize(
	('encryption', 'lvm', 'raid', 'between'),
	[
		(None, False, False, 'block filesystems'),
		(EncryptionType.LUKS, False, False, 'block sd-encrypt filesystems'),
		# https://wiki.archlinux.org/title/Dm-crypt/Encrypting_an_entire_system#Configuring_mkinitcpio_3
		# the volume group needs its device online before lvm2 activates it
		(None, True, False, 'block lvm2 filesystems'),
		(
			EncryptionType.LVM_ON_LUKS,
			True,
			False,
			'block sd-encrypt lvm2 filesystems',
		),
		(
			EncryptionType.LUKS_ON_LVM,
			True,
			False,
			'block sd-encrypt lvm2 filesystems',
		),
		(None, False, True, 'block mdadm_udev filesystems'),
		# sd-encrypt cannot open a container on an array not yet assembled
		(
			EncryptionType.LUKS,
			False,
			True,
			'block mdadm_udev sd-encrypt filesystems',
		),
	],
)
def test_layout_hooks_land_in_mkinitcpio_conf(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	encryption: EncryptionType | None,
	lvm: bool,
	raid: bool,
	between: str,
) -> None:
	monkeypatch.setattr(hardware.SysInfo, 'arch', staticmethod(lambda: 'x86_64'))
	conf = tmp_path / 'etc/mkinitcpio.conf'
	conf.parent.mkdir()
	conf.write_text(STOCK_CONF)

	initramfs = Initramfs()
	initramfs.add_layout(_layout(encryption, lvm, raid))
	initramfs.write_conf(tmp_path)

	assert conf.read_text() == STOCK_CONF.replace(
		'HOOKS=(base udev autodetect modconf block filesystems keyboard fsck)',
		'HOOKS=(base systemd autodetect microcode modconf kms keyboard '
		f'sd-vconsole {between} fsck)',
	)


@pytest.mark.parametrize(('arch', 'present'), [('x86_64', True), ('aarch64', False)])
def test_microcode_hook_only_where_it_applies(
	monkeypatch: pytest.MonkeyPatch, arch: str, present: bool
) -> None:
	monkeypatch.setattr(hardware.SysInfo, 'arch', staticmethod(lambda: arch))

	assert ('microcode' in Initramfs().hooks) is present
