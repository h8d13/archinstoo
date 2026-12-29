# systemd finds an encrypted /home itself, any other LUKS partition beside the
# root needs a crypttab entry or its mount times out into emergency mode. A
# keyfile only when the root holding it is encrypted.

from pathlib import Path

import pytest

from archinstoo.lib.disk import keyfiles
from archinstoo.lib.disk.keyfiles import KeyFileGenerator
from archinstoo.lib.disk.luks import Luks2
from archinstoo.lib.models.device import (
	DiskEncryption,
	EncryptionType,
	FilesystemType,
	ModificationStatus,
	PartitionModification,
	PartitionType,
	SectorSize,
	Size,
	SubvolumeModification,
	Unit,
)


def _part(
	mountpoint: Path | None, subvols: list[SubvolumeModification] | None = None
) -> PartitionModification:
	size = Size(1, Unit.MiB, SectorSize.default())
	return PartitionModification(
		status=ModificationStatus.CREATE,
		type=PartitionType.PRIMARY,
		start=size,
		length=size,
		fs_type=FilesystemType.BTRFS if subvols else FilesystemType.EXT4,
		mountpoint=mountpoint,
		dev_path=Path('/dev/vda2'),
		btrfs_subvols=subvols or [],
	)


_SRV = _part(Path('/srv'))
_PLAIN_ROOT = _part(Path('/'))
_SUBVOL_ROOT = _part(None, [SubvolumeModification(Path('@'), Path('/'))])


@pytest.mark.parametrize(
	('encrypted', 'entry'),
	[
		([_PLAIN_ROOT, _SRV], 'keyfile'),
		([_SUBVOL_ROOT, _SRV], 'keyfile'),
		([_SRV], 'prompt'),
	],
	ids=['root', 'btrfs-root', 'srv-only'],
)
def test_srv_gets_a_crypttab_entry(
	monkeypatch: pytest.MonkeyPatch,
	tmp_path: Path,
	encrypted: list[PartitionModification],
	entry: str,
) -> None:
	entries: list[tuple[str | None, str]] = []

	class _Luks:
		def __init__(
			self, _dev: Path, mapper_name: str | None, **_: object
		) -> None:
			self.name = mapper_name

		def create_keyfile(self, *_: object, **__: object) -> None:
			entries.append((self.name, 'keyfile'))

		def create_crypttab_entry(self, _target: Path) -> None:
			entries.append((self.name, 'prompt'))

	monkeypatch.setattr(keyfiles, 'Luks2', _Luks)
	enc = DiskEncryption(EncryptionType.LUKS, partitions=encrypted)

	KeyFileGenerator(tmp_path, enc).generate()

	assert entries == [(_SRV.mapper_name, entry)]


def test_crypttab_entry_before_the_base_system(
	monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
	# key files are generated before pacstrap, nothing made /etc yet
	monkeypatch.setattr(Luks2, '_get_luks_uuid', lambda _self: 'abcd')

	Luks2(Path('/dev/vda3'), mapper_name='srv').create_crypttab_entry(tmp_path)

	assert (tmp_path / 'etc/crypttab').read_text() == 'srv UUID=abcd none luks\n'
