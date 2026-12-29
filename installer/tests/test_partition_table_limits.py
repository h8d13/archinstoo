# MBR entries hold start LBA and length as uint32, so a disk larger than
# 2^32 sectors has a tail no MBR layout can reach.
# https://github.com/archlinux/archinstall/issues/2087

from pathlib import Path

import pytest

from archinstoo.lib.disk.device_handler import DeviceHandler
from archinstoo.lib.disk.partitioning_menu import PartitioningList
from archinstoo.lib.disk.selectors import default_partition_table
from archinstoo.lib.exceptions import DiskError
from archinstoo.lib.models.device import (
	BDevice,
	DeviceModification,
	FilesystemType,
	ModificationStatus,
	PartitionModification,
	PartitionTable,
	PartitionType,
	SectorSize,
	Size,
	Unit,
	_DeviceInfo,
)

S512 = SectorSize(512, Unit.B)
S4K = SectorSize(4096, Unit.B)


class _StubDisk:
	# using_gpt reads the label off the parted disk when nothing is wiped
	def __init__(self, table: PartitionTable) -> None:
		self.type = table.value


def _device(
	total: Size, sector_size: SectorSize, table: PartitionTable = PartitionTable.GPT
) -> BDevice:
	info = _DeviceInfo(
		'stub', Path('/dev/vda'), 'disk', total, [], sector_size, False, False
	)
	return BDevice(disk=_StubDisk(table), device_info=info, partition_infos=[])  # type: ignore[arg-type]


def _part(start: Size, length: Size) -> PartitionModification:
	return PartitionModification(
		status=ModificationStatus.CREATE,
		type=PartitionType.PRIMARY,
		start=start,
		length=length,
		fs_type=FilesystemType.EXT4,
		mountpoint=Path('/'),
	)


@pytest.mark.parametrize(
	('wipe', 'default'),
	[
		# both paths: a fresh msdos table, and an existing one being added to
		(True, PartitionTable.MBR),
		(False, PartitionTable.MBR),
		# a UEFI disk on an MBR label: the handler default said GPT, so the
		# ceiling used to be skipped here
		(False, PartitionTable.GPT),
	],
)
def test_partition_rejects_an_unaddressable_mbr_layout(
	monkeypatch: pytest.MonkeyPatch, wipe: bool, default: PartitionTable
) -> None:
	# __init__ scans the host's real disks
	handler = DeviceHandler.__new__(DeviceHandler)
	wiped: list[BDevice] = []
	monkeypatch.setattr(handler, 'wipe_dev', wiped.append)
	device = _device(Size(4, Unit.TiB, S512), S512, table=PartitionTable.MBR)
	mod = DeviceModification(
		device=device,
		wipe=wipe,
		partitions=[_part(Size(1, Unit.MiB, S512), Size(3, Unit.TiB, S512))],
		partition_table=PartitionTable.MBR if wipe else None,
	)

	with pytest.raises(DiskError, match='ends past what msdos can address'):
		handler.partition(mod, default)
	assert wiped == []


def test_partition_accepts_the_same_layout_on_gpt() -> None:
	device = _device(Size(4, Unit.TiB, S512), S512)
	mod = DeviceModification(
		device=device,
		wipe=True,
		partitions=[_part(Size(1, Unit.MiB, S512), Size(3, Unit.TiB, S512))],
		partition_table=PartitionTable.GPT,
	)

	DeviceHandler._validate_addressable(mod, PartitionTable.GPT)


@pytest.mark.parametrize(
	('uefi', 'total', 'sector_size', 'expected'),
	[
		(False, Size(64, Unit.GiB, S512), S512, PartitionTable.MBR),
		(False, Size(4, Unit.TiB, S512), S512, PartitionTable.GPT),
		# the same disk fits inside MBR once the sectors are 4K
		(False, Size(4, Unit.TiB, S4K), S4K, PartitionTable.MBR),
		(True, Size(64, Unit.GiB, S512), S512, PartitionTable.GPT),
	],
)
def test_default_table_is_mbr_only_on_bios_below_the_ceiling(
	monkeypatch: pytest.MonkeyPatch,
	uefi: bool,
	total: Size,
	sector_size: SectorSize,
	expected: PartitionTable,
) -> None:
	monkeypatch.setattr(
		'archinstoo.lib.hardware.SysInfo.has_uefi', staticmethod(lambda: uefi)
	)
	assert default_partition_table(_device(total, sector_size)) == expected


@pytest.mark.parametrize(
	('table', 'expected'),
	[
		(PartitionTable.MBR, '2 TiB'),
		(PartitionTable.GPT, '4 TiB'),
	],
)
def test_menu_free_space_stops_where_the_table_does(
	table: PartitionTable, expected: str
) -> None:
	# msdos used to offer the whole 4 TiB, failing later at partitioning
	mod = DeviceModification(
		device=_device(Size(4, Unit.TiB, S512), S512),
		wipe=True,
		partition_table=table,
	)
	free = PartitioningList(mod, table).as_segments([])[0].segment
	assert free.end.format_highest() == expected
