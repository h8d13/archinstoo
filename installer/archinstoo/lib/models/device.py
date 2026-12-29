import json
import math
import uuid
from dataclasses import dataclass, field
from enum import Enum, StrEnum, auto
from functools import total_ordering
from itertools import zip_longest
from pathlib import Path
from typing import TYPE_CHECKING, Any, NotRequired, Self, TypedDict, override

if TYPE_CHECKING:
	import builtins
	from collections.abc import Callable, Sequence

	from parted import Disk, Geometry, Partition

	from archinstoo.lib.disk.device_handler import DeviceHandler

from archinstoo.lib.models.bootloader import Bootloader
from archinstoo.lib.models.firmware import Arch
from archinstoo.lib.models.packages import FIDO2_PACKAGES, LVM_PACKAGES, RAID_PACKAGES
from archinstoo.lib.models.users import Password
from archinstoo.lib.output import debug, warn

# libparted PED_PARTITION_* values, re-exported verbatim by pyparted.
# Inlined (stable C ABI) so models never need pyparted at import time:
# scripts that don't touch disk state run without it installed.
_PED_PARTITION_NORMAL = 0
_PED_PARTITION_BOOT = 1
_PED_PARTITION_SWAP = 3
_PED_PARTITION_BIOS_GRUB = 12
_PED_PARTITION_ESP = 18
_PED_PARTITION_BLS_BOOT = 20
_PED_PARTITION_LINUX_HOME = 21

ENC_IDENTIFIER = 'ainst'
DEFAULT_ITER_TIME = 10000
# encrypted /boot overrides: GRUB unlocks it with unaccelerated crypto and
# a small heap, so slots get clamped regardless of the user's iter_time
BOOT_ITER_TIME = 200
BOOT_PBKDF_MEMORY = 32 * 1024


class LuksPbkdf(Enum):
	Argon2id = 'argon2id'
	# data-independent variant: side-channel hardened, weaker offline
	Argon2i = 'argon2i'
	Pbkdf2 = 'pbkdf2'

	def display_name(self) -> str:
		match self:
			case LuksPbkdf.Argon2id:
				return 'Argon2id (Recommended)'
			case LuksPbkdf.Argon2i:
				return 'Argon2i'
			case LuksPbkdf.Pbkdf2:
				return 'PBKDF2'

	@property
	def is_argon2(self) -> bool:
		# both argon2 variants take --pbkdf-memory and need the
		# reduced-memory treatment for GRUB-decrypted /boot
		return self.value.startswith('argon2')


class EncryptionCipher(Enum):
	# None passed to cryptsetup means its built-in default (aes-xts-plain64).
	AES_XTS_PLAIN64 = 'aes-xts-plain64'
	# For CPUs without AES acceleration. Composite spec: kernel rejects
	# it unless both stream and block cipher are named (xchacha12,aes).
	# xchacha12 = faster (Android default), xchacha20 = wider margin.
	ADIANTUM_XCHACHA12_PLAIN64 = 'xchacha12,aes-adiantum-plain64'
	ADIANTUM_XCHACHA20_PLAIN64 = 'xchacha20,aes-adiantum-plain64'
	# AES finalist, conservative margin (32 rounds), bitslices well
	# on AVX2 despite no dedicated hw acceleration.
	SERPENT_XTS_PLAIN64 = 'serpent-xts-plain64'
	# Wide-block AES mode, AES-NI accelerated.
	AES_HCTR2_PLAIN64 = 'aes-hctr2-plain64'
	# Not a NIST pick; standardized via ISO/IEC, NESSIE, CRYPTREC.
	# AVX2 accelerated.
	CAMELLIA_XTS_PLAIN64 = 'camellia-xts-plain64'

	@property
	def key_size(self) -> int:
		# XTS splits the key blob in half (data + tweak), so 512 =>
		# 256-bit cipher. Adiantum and HCTR2 take a single unsplit
		# 256-bit key; passing 512 makes cryptsetup fail.
		if '-xts-' in self.value:
			return 512
		return 256


class DiskLayoutType(Enum):
	Default = 'default-layout'
	Manual = 'manual-partitioning'
	Pre_mount = 'pre-mounted-config'

	def display_msg(self) -> str:
		match self:
			case DiskLayoutType.Default:
				return 'Use a best-effort default partition layout'
			case DiskLayoutType.Manual:
				return 'Manual Partitioning'
			case DiskLayoutType.Pre_mount:
				return 'Pre-mounted configuration'


class _DiskLayoutConfigurationSerialization(TypedDict):
	config_type: str
	device_modifications: NotRequired[list[_DeviceModificationSerialization]]
	lvm_config: NotRequired[_LvmConfigurationSerialization]
	# parse-only, json() never emits it (passphrase hygiene)
	disk_encryption: NotRequired[_DiskEncryptionSerialization]
	mountpoint: NotRequired[str]
	btrfs_options: NotRequired[_BtrfsOptionsSerialization]


@dataclass
class DiskLayoutConfiguration:
	config_type: DiskLayoutType
	device_modifications: list[DeviceModification] = field(default_factory=list)
	lvm_config: LvmConfiguration | None = None
	disk_encryption: DiskEncryption | None = None
	btrfs_options: BtrfsOptions | None = None

	# used for pre-mounted config
	mountpoint: Path | None = None

	@classmethod
	def running_system(cls) -> Self:
		return cls(config_type=DiskLayoutType.Pre_mount, mountpoint=Path('/'))

	def json(self) -> _DiskLayoutConfigurationSerialization:
		if self.config_type == DiskLayoutType.Pre_mount:
			return {
				'config_type': self.config_type.value,
				'mountpoint': str(self.mountpoint),
			}
		config: _DiskLayoutConfigurationSerialization = {
			'config_type': self.config_type.value,
			'device_modifications': [
				mod.json() for mod in self.device_modifications
			],
		}

		if self.lvm_config:
			config['lvm_config'] = self.lvm_config.json()

		# parse-only: never written back, the passphrase would land in
		# plaintext in every saved/debug config copy

		if self.btrfs_options:
			config['btrfs_options'] = self.btrfs_options.json()

		return config

	@classmethod
	def parse_arg(
		cls,
		disk_config: _DiskLayoutConfigurationSerialization,
		device_handler: DeviceHandler,
	) -> Self | None:
		device_modifications: list[DeviceModification] = []
		config_type = disk_config.get('config_type', None)

		if not config_type:
			raise ValueError(
				'Missing disk layout configuration: config_type'
			)

		config = cls(
			config_type=DiskLayoutType(config_type),
			device_modifications=device_modifications,
		)

		if config_type == DiskLayoutType.Pre_mount.value:
			if not (mountpoint := disk_config.get('mountpoint')):
				raise ValueError(
					'Must set a mountpoint when layout '
					'type is pre-mount'
				)

			path = Path(str(mountpoint))

			mods = device_handler.detect_pre_mounted_mods(path)
			device_modifications.extend(mods)
			config.disk_encryption = DiskEncryption.from_pre_mounted(mods)

			config.mountpoint = path

			return config

		for entry in disk_config.get('device_modifications', []):
			device_path = (
				Path(entry['device'])
				if entry.get('device', None)
				else None
			)

			if not device_path:
				warn('Skipping disk config entry without a device path')
				continue

			device = device_handler.get_device(device_path)

			if not device:
				warn(
					'Skipping disk config entry: device '
					f'{device_path} not found on this system'
				)
				continue

			# /dev/nvme0n1 is whatever enumerated first today; the
			# saved serial is the disk
			# https://github.com/archlinux/archinstall/issues/2488
			saved_serial = entry.get('serial')
			live_serial = device.device_info.serial
			if saved_serial and saved_serial != live_serial:
				raise ValueError(
					f'{device_path} is serial '
					f'{live_serial or "unknown"}, this config was '
					f'saved for {saved_serial}: refusing to touch '
					'it'
				)

			table = entry.get('partition_table')
			device_modification = DeviceModification(
				wipe=entry.get('wipe', False),
				device=device,
				partition_table=PartitionTable(table)
				if table
				else None,
			)

			device_partitions: list[PartitionModification] = []

			for partition in entry.get('partitions', []):
				flags = [
					flag
					for f in partition.get('flags', [])
					if (flag := PartitionFlag.from_string(f))
				]

				device_partition = PartitionModification(
					status=ModificationStatus(partition['status']),
					fs_type=FilesystemType(fs_type)
					if (fs_type := partition.get('fs_type'))
					else None,
					start=Size.parse_args(partition['start']),
					length=Size.parse_args(partition['size']),
					mount_options=partition.get(
						'mount_options', []
					),
					mountpoint=Path(mountpoint)
					if (mountpoint := partition.get('mountpoint'))
					else None,
					dev_path=Path(dev_path)
					if (dev_path := partition.get('dev_path'))
					else None,
					type=PartitionType(partition['type']),
					flags=flags,
					btrfs_subvols=SubvolumeModification.parse_args(
						partition.get('btrfs', [])
					),
					obj_id=str(partition['obj_id']),
				)
				if device_partition.exists():
					_take_live_ids(device_partition, device)
				device_partitions.append(device_partition)

			device_modification.partitions = device_partitions
			device_modifications.append(device_modification)

		for dev_mod in device_modifications:
			dev_mod.partitions.sort(
				key=lambda p: (not p.is_delete(), p.start)
			)

			non_delete_partitions = [
				part_mod
				for part_mod in dev_mod.partitions
				if not part_mod.is_delete()
			]

			if not non_delete_partitions:
				continue

			first = non_delete_partitions[0]
			if (
				first.status == ModificationStatus.CREATE
				and not first.start.is_valid_start()
			):
				raise ValueError(
					'First partition must start at no '
					'less than 1 MiB'
				)

			for i, current_partition in enumerate(
				non_delete_partitions[1:], start=1
			):
				previous_partition = non_delete_partitions[i - 1]
				if (
					current_partition.status
					== ModificationStatus.CREATE
					and current_partition.start
					< previous_partition.end
				):
					raise ValueError('Partitions overlap')

			create_partitions = [
				part_mod
				for part_mod in non_delete_partitions
				if part_mod.status == ModificationStatus.CREATE
			]

			if not create_partitions:
				continue

			for part in create_partitions:
				if not (
					part.start.is_aligned()
					and part.length.is_aligned()
				):
					raise ValueError('Partition is misaligned')

			last = create_partitions[-1]
			total_size = dev_mod.device.device_info.total_size
			if dev_mod.using_gpt(device_handler.partition_table):
				if last.end > total_size.gpt_end():
					raise ValueError(
						'Partition overlaps backup GPT header'
					)
			elif last.end > total_size.align_down():
				raise ValueError('Partition too large for device')

		# Parse LVM configuration from settings
		if (lvm_arg := disk_config.get('lvm_config', None)) is not None:
			config.lvm_config = LvmConfiguration.parse_arg(lvm_arg, config)

		if (enc_arg := disk_config.get('disk_encryption', None)) is not None:
			config.disk_encryption = DiskEncryption.parse_arg(
				enc_arg, config
			)

		# plain luks has no lvm branch, the volume group would never exist
		if (
			config.lvm_config
			and config.disk_encryption
			and config.disk_encryption.encryption_type
			== EncryptionType.LUKS
		):
			raise ValueError('lvm_config needs lvm_on_luks or luks_on_lvm')

		if (
			config.offers_snapshots()
			and (btrfs_arg := disk_config.get('btrfs_options', None))
			is not None
		):
			config.btrfs_options = BtrfsOptions.parse_arg(btrfs_arg)

		return config

	@property
	def encryption(self) -> DiskEncryption:
		# what the install steps read: no encryption set is type NO_ENCRYPTION
		return self.disk_encryption or DiskEncryption()

	def filesystems(self) -> Sequence[PartitionModification | LvmVolume]:
		# what the target runs on. With LVM that is the volumes alone, the
		# partitions under them are PVs
		if self.lvm_config:
			return self.lvm_config.get_all_volumes()
		return [
			part
			for mod in self.device_modifications
			for part in mod.partitions
			if part.fs_type and not part.is_delete()
		]

	def fs_types(self) -> list[FilesystemType]:
		return [vol.fs_type for vol in self.filesystems() if vol.fs_type]

	def on_raid(self) -> bool:
		return any(
			isinstance(vol, PartitionModification) and vol.on_raid
			for vol in self.filesystems()
		)

	def packages(self) -> list[str]:
		# what the base system needs to assemble, unlock and mount this layout
		packages = [
			pkg for fs in self.fs_types() if (pkg := fs.installation_pkg)
		]
		if self.lvm_config:
			packages.extend(LVM_PACKAGES)
		if self.on_raid():
			packages.extend(RAID_PACKAGES)
		if self.encryption.fido2_device:
			packages.extend(FIDO2_PACKAGES)
		return packages

	def has_default_btrfs_vols(self) -> bool:
		# btrfs on LVM carries its subvolumes on the LV
		vols: list[PartitionModification | LvmVolume] = [
			part
			for mod in self.device_modifications
			for part in mod.partitions
		]
		if self.lvm_config:
			vols += self.lvm_config.get_all_volumes()

		return any(
			vol.is_create_or_modify()
			and vol.fs_type == FilesystemType.BTRFS
			and any(
				subvol.is_default_root() for subvol in vol.btrfs_subvols
			)
			for vol in vols
		)

	def offers_snapshots(self) -> bool:
		# snapper/timeshift only on the default layout: a manual or pre-mounted
		# one may carry @ at / and still lay snapshots out its own way
		return (
			self.config_type == DiskLayoutType.Default
			and self.has_default_btrfs_vols()
		)

	def btrfs_snapshot_type(self) -> SnapshotType | None:
		if not self.offers_snapshots():
			return None
		snapshot_config = (
			self.btrfs_options.snapshot_config
			if self.btrfs_options
			else None
		)
		return snapshot_config.snapshot_type if snapshot_config else None

	def snapper_rollback(self, bootloader: Bootloader | None) -> bool:
		# `snapper rollback` boots whatever the btrfs default subvolume is, so
		# the root is left unpinned. GRUB pins it in grub.cfg on its own and
		# boots snapshots through grub-btrfs
		snapper = self.btrfs_snapshot_type() == SnapshotType.Snapper
		return snapper and bootloader not in {None, Bootloader.Grub}

	# layout-wide lookups, first match across devices, shared by the installer
	# and the bootloader pre-flight
	def get_efi_partition(self) -> PartitionModification | None:
		return self._first_partition(DeviceModification.get_efi_partition)

	def get_boot_partition(self) -> PartitionModification | None:
		return self._first_partition(DeviceModification.get_boot_partition)

	def get_root_partition(self) -> PartitionModification | None:
		return self._first_partition(DeviceModification.get_root_partition)

	def get_root(self) -> PartitionModification | LvmVolume | None:
		# an LVM root is a volume, the partitions under it are PVs
		if self.lvm_config:
			return self.lvm_config.get_root_volume()
		return self.get_root_partition()

	def _first_partition(
		self,
		pick: Callable[[DeviceModification], PartitionModification | None],
	) -> PartitionModification | None:
		for mod in self.device_modifications:
			if partition := pick(mod):
				return partition
		return None


# an MBR entry stores the start LBA and the length as uint32, so nothing past
# 2^32-1 sectors is reachable: just under 2 TiB at 512B sectors, 16 TiB at 4K.
# parted rejects the partition outright rather than truncating it.
# https://github.com/archlinux/archinstall/issues/2087
_MBR_MAX_SECTORS = 2**32 - 1


class PartitionTable(Enum):
	GPT = 'gpt'
	MBR = 'msdos'

	def is_gpt(self) -> bool:
		return self == PartitionTable.GPT

	def is_mbr(self) -> bool:
		return self == PartitionTable.MBR

	def max_addressable(self, sector_size: SectorSize) -> Size | None:
		# GPT's 64-bit LBAs outrun any disk that exists, so
		# only MBR has a ceiling
		if self.is_mbr():
			return Size(_MBR_MAX_SECTORS, Unit.sectors, sector_size)
		return None

	def usable_end(self, total_size: Size, sector_size: SectorSize) -> Size:
		# where a layout on this table has to stop: GPT keeps its backup header
		# in the last MiB, MBR simply cannot address past its ceiling
		if self.is_gpt():
			return total_size.gpt_end()

		limit = self.max_addressable(sector_size)
		return min(total_size, limit) if limit else total_size


class Units(Enum):
	BINARY = 'binary'
	DECIMAL = 'decimal'


class Unit(Enum):
	B = 1  # byte
	kB = 1000**1  # noqa: N815 - SI spelling, kilobyte
	MB = 1000**2  # megabyte
	GB = 1000**3  # gigabyte
	TB = 1000**4  # terabyte
	PB = 1000**5  # petabyte
	EB = 1000**6  # exabyte
	ZB = 1000**7  # zettabyte
	YB = 1000**8  # yottabyte

	KiB = 1024**1  # kibibyte
	MiB = 1024**2  # mebibyte
	GiB = 1024**3  # gibibyte
	TiB = 1024**4  # tebibyte
	PiB = 1024**5  # pebibyte
	EiB = 1024**6  # exbibyte
	ZiB = 1024**7  # zebibyte
	YiB = 1024**8  # yobibyte

	sectors = 'sectors'  # size in sector

	@classmethod
	def get_all_units(cls) -> list[str]:
		return [u.name for u in cls]

	@classmethod
	def get_si_units(cls) -> list[Self]:
		return [u for u in cls if 'i' not in u.name and u.name != 'sectors']

	@classmethod
	def get_binary_units(cls) -> list[Self]:
		return [u for u in cls if 'i' in u.name or u.name == 'B']


class _SectorSizeSerialization(TypedDict):
	value: int
	unit: str


@dataclass
class SectorSize:
	value: int
	unit: Unit

	def __post_init__(self) -> None:
		match self.unit:
			case Unit.sectors:
				raise ValueError(
					'Unit type sector not allowed for SectorSize'
				)
			case _:
				pass

	@classmethod
	def default(cls) -> Self:
		return cls(512, Unit.B)

	def json(self) -> _SectorSizeSerialization:
		return {
			'value': self.value,
			'unit': self.unit.name,
		}

	@classmethod
	def parse_args(cls, arg: _SectorSizeSerialization) -> Self:
		return cls(
			arg['value'],
			Unit[arg['unit']],
		)

	def normalize(self) -> int:
		# will normalize the value of the unit to Byte
		return int(self.value * self.unit.value)


class _SizeSerialization(TypedDict):
	value: int
	unit: str
	sector_size: _SectorSizeSerialization


# frozen: instances are hashed by normalized byte count, mutation would break
# the set/dict contract. total_ordering derives the rest from __lt__ + __eq__
@total_ordering
@dataclass(frozen=True)
class Size:
	value: int
	unit: Unit
	sector_size: SectorSize

	def __post_init__(self) -> None:
		if not isinstance(self.sector_size, SectorSize):
			raise TypeError('sector size must be of type SectorSize')

	def json(self) -> _SizeSerialization:
		return {
			'value': self.value,
			'unit': self.unit.name,
			'sector_size': self.sector_size.json(),
		}

	@classmethod
	def parse_args(cls, size_arg: _SizeSerialization) -> Self:
		sector_size = size_arg['sector_size']

		return cls(
			size_arg['value'],
			Unit[size_arg['unit']],
			SectorSize.parse_args(sector_size),
		)

	def convert(
		self,
		target_unit: Unit,
		sector_size: SectorSize | None = None,
	) -> Size:
		if target_unit == Unit.sectors and sector_size is None:
			raise ValueError(
				'If target has unit sector, a sector size '
				'must be provided'
			)

		if self.unit == target_unit:
			return self
		if self.unit == Unit.sectors:
			norm = self._normalize()
			return Size(norm, Unit.B, self.sector_size).convert(
				target_unit, sector_size
			)
		if target_unit == Unit.sectors and sector_size is not None:
			norm = self._normalize()
			sectors = math.ceil(norm / sector_size.value)
			return Size(sectors, Unit.sectors, sector_size)
		value = int(self._normalize() / target_unit.value)
		return Size(value, target_unit, self.sector_size)

	def format_size(
		self,
		target_unit: Unit,
		sector_size: SectorSize | None = None,
		include_unit: bool = True,
	) -> str:
		target_size = self.convert(target_unit, sector_size)

		if include_unit:
			return f'{target_size.value} {target_unit.name}'
		return f'{target_size.value}'

	def binary_unit_highest(self, include_unit: bool = True) -> str:
		binary_units = Unit.get_binary_units()

		size = float(self._normalize())
		unit = Unit.KiB
		base_value = unit.value

		for binary_unit in binary_units:
			unit = binary_unit
			if size < base_value:
				break
			size /= base_value

		formatted_size = f'{size:.1f}'

		formatted_size = formatted_size.removesuffix('.0')

		if not include_unit:
			return formatted_size

		return f'{formatted_size} {unit.name}'

	def si_unit_highest(self, include_unit: bool = True) -> str:
		si_units = Unit.get_si_units()

		all_si_values = [self.convert(si) for si in si_units]
		filtered = filter(lambda x: x.value >= 1, all_si_values)

		# we have to get the max by the unit value as we're interested
		# in getting the value in the highest possible unit without floats
		si_value = max(filtered, key=lambda x: x.unit.value)

		if include_unit:
			return f'{si_value.value} {si_value.unit.name}'
		return f'{si_value.value}'

	def format_highest(
		self, include_unit: bool = True, units: Units = Units.BINARY
	) -> str:
		if units == Units.BINARY:
			return self.binary_unit_highest(include_unit)
		return self.si_unit_highest(include_unit)

	def is_valid_start(self) -> bool:
		return self >= Size(1, Unit.MiB, self.sector_size)

	def align_down(self) -> Size:
		align_norm = Unit.MiB.value
		src_norm = self._normalize()
		return self - Size(abs(src_norm % align_norm), Unit.B, self.sector_size)

	def is_aligned(self) -> bool:
		return self == self.align_down()

	def align_up(self) -> Size:
		if self.is_aligned():
			return self
		return self.align_down() + Size(1, Unit.MiB, self.sector_size)

	def gpt_end(self) -> Size:
		return self - Size(1, Unit.MiB, self.sector_size)

	def _normalize(self) -> int:
		# will normalize the value of the unit to Byte using
		# previous helper + none check
		if self.unit == Unit.sectors and self.sector_size is not None:
			return self.value * self.sector_size.normalize()
		return int(self.value * self.unit.value)

	def __sub__(self, other: Size) -> Size:
		src_norm = self._normalize()
		dest_norm = other._normalize()
		return Size(abs(src_norm - dest_norm), Unit.B, self.sector_size)

	def __add__(self, other: Size) -> Size:
		src_norm = self._normalize()
		dest_norm = other._normalize()
		return Size(abs(src_norm + dest_norm), Unit.B, self.sector_size)

	def __lt__(self, other: Size) -> bool:
		return self._normalize() < other._normalize()

	@override
	def __eq__(self, other: object) -> bool:
		if not isinstance(other, Size):
			return NotImplemented

		return self._normalize() == other._normalize()

	# same key as __eq__: 1 GiB and 1024 MiB hash alike
	@override
	def __hash__(self) -> int:
		return hash(self._normalize())


class BtrfsMountOption(Enum):
	compress = 'compress=zstd:1'
	nodatacow = 'nodatacow'
	noatime = 'noatime'


# member name = what a config spells to flip the option ('exec', 'fmask=0022'),
# value = the hardened form we mount with
class BootMountOption(Enum):
	dev = 'nodev'
	suid = 'nosuid'
	exec = 'noexec'
	symfollow = 'nosymfollow'
	fmask = 'fmask=0177'
	dmask = 'dmask=0077'


@dataclass
class _BtrfsSubvolumeInfo:
	name: Path
	mountpoint: Path | None


@dataclass
class _PartitionInfo:
	partition: Partition
	# parted names are GPT-only: `name` is None on MBR labels
	name: str | None
	type: PartitionType
	fs_type: FilesystemType | None
	path: Path
	start: Size
	length: Size
	flags: list[PartitionFlag]
	partn: int | None
	partuuid: str | None
	uuid: str | None
	disk: Disk
	mountpoints: list[Path]
	btrfs_subvol_infos: list[_BtrfsSubvolumeInfo] = field(default_factory=list)

	@property
	def sector_size(self) -> SectorSize:
		sector_size = self.partition.geometry.device.sectorSize
		return SectorSize(sector_size, Unit.B)

	def table_data(self) -> dict[str, str]:
		end = self.start + self.length

		part_info = {
			'Name': self.name or '',
			'Type': self.type.value,
			'Filesystem': self.fs_type.value if self.fs_type else 'Unknown',
			'Path': str(self.path),
			'Start': self.start.format_size(
				Unit.sectors, self.sector_size, include_unit=False
			),
			'End': end.format_size(
				Unit.sectors, self.sector_size, include_unit=False
			),
			'Size': self.length.format_highest(),
			'Flags': ', '.join([f.description for f in self.flags]),
		}

		if self.btrfs_subvol_infos:
			part_info['Btrfs vol.'] = (
				f'{len(self.btrfs_subvol_infos)} subvolumes'
			)

		return part_info

	@classmethod
	def from_partition(
		cls,
		partition: Partition,
		lsblk_info: LsblkInfo,
		fs_type: FilesystemType | None,
		btrfs_subvol_infos: list[_BtrfsSubvolumeInfo] | None = None,
	) -> Self:
		if btrfs_subvol_infos is None:
			btrfs_subvol_infos = []

		partition_type = PartitionType.get_type_from_code(partition.type)
		flags = [f for f in PartitionFlag if partition.getFlag(f.flag_id)]

		# on GPT, parted's BOOT and ESP flags are aliases for the same
		# EFI System Partition type; deduplicate to avoid showing both
		if (
			partition.disk.type == PartitionTable.GPT.value
			and PartitionFlag.BOOT in flags
			and PartitionFlag.ESP in flags
		):
			flags.remove(PartitionFlag.BOOT)

		start = Size(
			partition.geometry.start,
			Unit.sectors,
			SectorSize(partition.disk.device.sectorSize, Unit.B),
		)

		length = Size(
			partition.getLength(unit='B'),
			Unit.B,
			SectorSize(partition.disk.device.sectorSize, Unit.B),
		)

		return cls(
			partition=partition,
			name=partition.name,
			type=partition_type,
			fs_type=fs_type,
			path=Path(partition.path),
			start=start,
			length=length,
			flags=flags,
			partn=lsblk_info.partn,
			partuuid=lsblk_info.partuuid,
			uuid=lsblk_info.uuid,
			disk=partition.disk,
			mountpoints=lsblk_info.mountpoints,
			btrfs_subvol_infos=btrfs_subvol_infos,
		)


@dataclass
class _DeviceInfo:
	model: str
	path: Path
	type: str
	total_size: Size
	free_space_regions: list[DeviceGeometry]
	sector_size: SectorSize
	read_only: bool
	dirty: bool
	# udev ID_SERIAL via lsblk; nvme0n1 vs nvme1n1 flips between
	# boots, this does not
	serial: str | None = None

	def table_data(self) -> dict[str, str | int | bool]:
		total_free_space = sum(
			region.get_length(unit=Unit.MiB)
			for region in self.free_space_regions
		)
		return {
			'Model': self.model,
			'Path': str(self.path),
			'Type': self.type,
			'Size': self.total_size.format_highest(),
			'Free space': int(total_free_space),
			'Sector size': self.sector_size.value,
			'Read only': self.read_only,
		}

	@classmethod
	def from_disk(cls, disk: Disk, serial: str | None = None) -> Self:
		import parted

		device = disk.device
		if device.type == 18:
			device_type = 'loop'
		elif device.type in parted.devices:
			device_type = parted.devices[device.type]
		else:
			debug(f'Device code unknown: {device.type}')
			device_type = parted.devices[parted.DEVICE_UNKNOWN]

		sector_size = SectorSize(device.sectorSize, Unit.B)
		free_space = [
			DeviceGeometry(g, sector_size)
			for g in disk.getFreeSpaceRegions()
		]

		return cls(
			model=device.model.strip(),
			path=Path(device.path),
			type=device_type,
			sector_size=sector_size,
			total_size=Size(
				device.getLength(unit='B'), Unit.B, sector_size
			),
			free_space_regions=free_space,
			read_only=device.readOnly,
			dirty=device.dirty,
			serial=serial,
		)


class _SubvolumeModificationSerialization(TypedDict):
	name: str
	mountpoint: str


@dataclass
class SubvolumeModification:
	name: Path
	mountpoint: Path | None = None

	@classmethod
	def from_existing_subvol_info(
		cls, info: _BtrfsSubvolumeInfo
	) -> SubvolumeModification:
		return cls(info.name, mountpoint=info.mountpoint)

	@classmethod
	def parse_args(
		cls, subvol_args: list[_SubvolumeModificationSerialization]
	) -> list[Self]:
		mods = []
		for entry in subvol_args:
			if not entry.get('name', None) or not entry.get(
				'mountpoint', None
			):
				debug(f'Subvolume arg is missing name: {entry}')
				continue

			mountpoint = (
				Path(entry['mountpoint'])
				if entry['mountpoint']
				else None
			)

			mods.append(cls(Path(entry['name']), mountpoint))

		return mods

	@property
	def relative_mountpoint(self) -> Path:
		# Will return the relative path based on the anchor
		# e.g. Path('/mnt/test') -> Path('mnt/test')
		if self.mountpoint is not None:
			return self.mountpoint.relative_to(self.mountpoint.anchor)

		raise ValueError('Mountpoint is not specified')

	def is_root(self) -> bool:
		if self.mountpoint:
			return self.mountpoint == Path('/')
		return False

	def is_default_root(self) -> bool:
		return self.name == Path('@') and self.is_root()

	def json(self) -> _SubvolumeModificationSerialization:
		return {'name': str(self.name), 'mountpoint': str(self.mountpoint)}

	def table_data(self) -> _SubvolumeModificationSerialization:
		return self.json()


class DeviceGeometry:
	def __init__(self, geometry: Geometry, sector_size: SectorSize) -> None:
		self._geometry = geometry
		self._sector_size = sector_size

	@property
	def start(self) -> int:
		start: int = self._geometry.start
		return start

	@property
	def end(self) -> int:
		end: int = self._geometry.end
		return end

	def get_length(self, unit: Unit = Unit.sectors) -> int:
		length: int = self._geometry.getLength(unit.name)
		return length

	def table_data(self) -> dict[str, str | int]:
		start = Size(self._geometry.start, Unit.sectors, self._sector_size)
		end = Size(self._geometry.end, Unit.sectors, self._sector_size)
		length = Size(
			self._geometry.getLength(), Unit.sectors, self._sector_size
		)

		start_str = (
			f'{self._geometry.start} / '
			f'{start.format_size(Unit.B, include_unit=False)}'
		)
		end_str = (
			f'{self._geometry.end} / '
			f'{end.format_size(Unit.B, include_unit=False)}'
		)
		length_str = (
			f'{self._geometry.getLength()} / '
			f'{length.format_size(Unit.B, include_unit=False)}'
		)

		return {
			'Sector size': self._sector_size.value,
			'Start (sector/B)': start_str,
			'End (sector/B)': end_str,
			'Size (sectors/B)': length_str,
		}


class FreeSpace:
	def __init__(self, start: Size, end: Size) -> None:
		# only the aligned span is usable, so a gap between off-grain
		# neighbours that rounds below the buffer is never offered
		self.start = start.align_up()
		self.end = end.align_down()

	@property
	def length(self) -> Size:
		return self.end - self.start

	def table_data(self) -> dict[str, str]:
		# Called for displaying size data in table format
		return {
			'Start': self.start.format_size(
				Unit.sectors, self.start.sector_size, include_unit=False
			),
			'End': self.end.format_size(
				Unit.sectors, self.start.sector_size, include_unit=False
			),
			'Size': self.length.format_highest(),
		}


@dataclass
class BDevice:
	disk: Disk
	device_info: _DeviceInfo
	partition_infos: list[_PartitionInfo]

	@override
	def __hash__(self) -> int:
		return hash(self.disk.device.path)


class PartitionType(StrEnum):
	BOOT = auto()
	PRIMARY = auto()
	UNKNOWN = 'unknown'

	@classmethod
	def get_type_from_code(cls, code: int) -> PartitionType:
		if code == _PED_PARTITION_NORMAL:
			return cls.PRIMARY
		debug(f'Partition code not supported: {code}')
		return cls.UNKNOWN

	def get_partition_code(self) -> int:
		if self == PartitionType.BOOT:
			return _PED_PARTITION_BOOT

		# UNKNOWN included: it reaches parted as a partition type, and None
		# is not one. A normal partition is the right fallback.
		return _PED_PARTITION_NORMAL


@dataclass(frozen=True)
class PartitionFlagDataMixin:
	flag_id: int
	alias: str | None = None


class PartitionFlag(PartitionFlagDataMixin, Enum):
	BOOT = _PED_PARTITION_BOOT
	XBOOTLDR = _PED_PARTITION_BLS_BOOT, 'bls_boot'
	ESP = _PED_PARTITION_ESP
	BIOS_GRUB = _PED_PARTITION_BIOS_GRUB, 'bios_grub'
	LINUX_HOME = _PED_PARTITION_LINUX_HOME, 'linux-home'
	SWAP = _PED_PARTITION_SWAP

	@property
	def description(self) -> str:
		return self.alias or self.name.lower()

	@classmethod
	def from_string(cls, s: str) -> Self | None:
		s = s.lower()

		for partition_flag in cls:
			if s in {partition_flag.name.lower(), partition_flag.alias}:
				return partition_flag

		debug(f'Partition flag not supported: {s}')
		return None


class PartitionGUID(Enum):
	# A list of Partition type GUIDs (lsblk -o+PARTTYPE) can be found here: https://en.wikipedia.org/wiki/GUID_Partition_Table#Partition_type_GUIDs

	LINUX_ROOT_AARCH64 = 'B921B045-1DF0-41C3-AF44-4C6F280D3FAE'
	LINUX_ROOT_X86_64 = '4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709'

	@classmethod
	def linux_root(cls, arch: str) -> PartitionGUID:
		# discoverable partitions spec keys root by arch: the wrong GUID
		# leaves systemd-gpt-auto-generator unable to find /
		if arch == Arch.AARCH64:
			return cls.LINUX_ROOT_AARCH64
		return cls.LINUX_ROOT_X86_64

	@property
	def bytes(self) -> builtins.bytes:
		return uuid.UUID(self.value).bytes


class FilesystemType(StrEnum):
	BTRFS = auto()
	EXT2 = auto()
	EXT3 = auto()
	EXT4 = auto()
	F2FS = auto()
	FAT12 = auto()
	FAT16 = auto()
	FAT32 = auto()
	XFS = auto()
	LINUX_SWAP = 'linux-swap'

	# this is not a FS known to parted, so be careful
	# with the usage from this enum
	CRYPTO_LUKS = 'crypto_LUKS'
	# marker for an LVM physical volume: not formatted (pvcreate handles it),
	# not mounted directly
	LVM = 'lvm'

	def is_fat(self) -> bool:
		return self in {
			FilesystemType.FAT12,
			FilesystemType.FAT16,
			FilesystemType.FAT32,
		}

	@property
	def fs_type_mount(self) -> str:
		match self:
			case FilesystemType.FAT32:
				return 'vfat'
			case _:
				return self.value

	@property
	def parted_value(self) -> str:
		return (
			self.value + '(v1)'
			if self == FilesystemType.LINUX_SWAP
			else self.value
		)

	@property
	def installation_pkg(self) -> str | None:
		match self:
			case FilesystemType.BTRFS:
				return 'btrfs-progs'
			case FilesystemType.XFS:
				return 'xfsprogs'
			case FilesystemType.F2FS:
				return 'f2fs-tools'
			case _:
				return None


class ModificationStatus(StrEnum):
	EXIST = 'existing'
	MODIFY = auto()
	DELETE = auto()
	CREATE = auto()


class _PartitionModificationSerialization(TypedDict):
	obj_id: str
	status: str
	type: str
	start: _SizeSerialization
	size: _SizeSerialization
	fs_type: NotRequired[str | None]
	mountpoint: NotRequired[str | None]
	mount_options: list[str]
	flags: list[str]
	btrfs: list[_SubvolumeModificationSerialization]
	dev_path: NotRequired[str | None]


def _take_live_ids(part_mod: PartitionModification, device: BDevice) -> None:
	# an existing partition's ids are live disk state, never saved in a
	# config: without them the bootloader writes root=UUID=None
	for info in device.partition_infos:
		if info.path == part_mod.dev_path:
			part_mod.partn = info.partn
			part_mod.partuuid = info.partuuid
			part_mod.uuid = info.uuid
			return


def has_separate_boot(
	boot_partition: PartitionModification,
	efi_partition: PartitionModification | None,
) -> bool:
	# BootloaderInstaller falls back to boot_partition = efi_partition when nothing
	# is mounted at /boot, so both names can be one object. Both getters walk
	# the same partition list, so identity is the whole question, and `!=`
	# answered it only by accident: obj_id is a per-instance uuid4 sitting in
	# the dataclass __eq__. Comparing dev_path instead reads tidier but is
	# wrong before partitioning, where every dev_path is still None.
	return efi_partition is not None and boot_partition is not efi_partition


# same set systemd mounts boot media with: partition_pick_mount_options in
# src/shared/dissect-image.c. FAT has no on-disk perms, hence the masks
def harden_boot_options(
	part_mod: PartitionModification, options: list[str]
) -> list[str]:
	if not (part_mod.is_efi() or part_mod.is_xbootldr() or part_mod.is_boot()):
		return options

	boot_opts = [BootMountOption.dev, BootMountOption.suid, BootMountOption.exec]

	# by designator, not fs type: a plain /boot keeps symlinks, UKI layouts use them
	if part_mod.is_efi() or part_mod.is_xbootldr():
		boot_opts.append(BootMountOption.symfollow)

	if part_mod.fs_type == FilesystemType.FAT32:
		boot_opts += [BootMountOption.fmask, BootMountOption.dmask]

	for opt in boot_opts:
		# mount takes the last occurrence, so appending over an option the
		# config already sets ('exec', 'fmask=0022') would override it
		if any(
			o in {opt.name, opt.value} or o.startswith(f'{opt.name}=')
			for o in options
		):
			continue
		options.append(opt.value)

	return options


@dataclass
class PartitionModification:
	status: ModificationStatus
	type: PartitionType
	start: Size
	length: Size
	fs_type: FilesystemType | None = None
	mountpoint: Path | None = None
	mount_options: list[str] = field(default_factory=list)
	flags: list[PartitionFlag] = field(default_factory=list)
	btrfs_subvols: list[SubvolumeModification] = field(default_factory=list)

	# only set if the device was created or exists
	dev_path: Path | None = None
	partn: int | None = None
	partuuid: str | None = None
	uuid: str | None = None
	# pre-mount: user-opened container, fs_type/mountpoint are the child's
	luks_mapper: str | None = None
	# pre-mount: dev_path is an md array, the initramfs has to assemble it
	on_raid: bool = False

	# per-instance identity for __hash__ and dict keys. str, not UUID: config
	# restores this from json as a string, and __hash__ reads it raw, so
	# mixing the two hashes one identity into two buckets
	obj_id: str = field(kw_only=True, default_factory=lambda: str(uuid.uuid4()))

	def __post_init__(self) -> None:
		if self.is_exists_or_modify() and not self.dev_path:
			raise ValueError(
				'If partition marked as existing a path must be set'
			)

		if self.status == ModificationStatus.CREATE and self.length.value <= 0:
			raise ValueError('Partition to create must have a length')

		if self.fs_type is None and self.status == ModificationStatus.MODIFY:
			raise ValueError(
				'FS type must not be empty on modifications '
				'with status type modify'
			)

	@override
	def __hash__(self) -> int:
		return hash(self.obj_id)

	@property
	def end(self) -> Size:
		return self.start + self.length

	@property
	def safe_dev_path(self) -> Path:
		if self.dev_path is None:
			raise ValueError('Device path was not set')
		return self.dev_path

	@property
	def safe_fs_type(self) -> FilesystemType:
		if self.fs_type is None:
			raise ValueError('File system type is not set')
		return self.fs_type

	@classmethod
	def from_existing_partition(cls, partition_info: _PartitionInfo) -> Self:
		if partition_info.btrfs_subvol_infos:
			mountpoint = None
			subvol_mods = [
				SubvolumeModification.from_existing_subvol_info(i)
				for i in partition_info.btrfs_subvol_infos
			]
		else:
			mountpoint = (
				partition_info.mountpoints[0]
				if partition_info.mountpoints
				else None
			)
			subvol_mods = []

		return cls(
			status=ModificationStatus.EXIST,
			type=partition_info.type,
			start=partition_info.start,
			length=partition_info.length,
			fs_type=partition_info.fs_type,
			dev_path=partition_info.path,
			partn=partition_info.partn,
			partuuid=partition_info.partuuid,
			uuid=partition_info.uuid,
			flags=partition_info.flags,
			mountpoint=mountpoint,
			btrfs_subvols=subvol_mods,
		)

	@property
	def relative_mountpoint(self) -> Path:
		# Will return the relative path based on the anchor
		# e.g. Path('/mnt/test') -> Path('mnt/test')
		if self.mountpoint:
			return self.mountpoint.relative_to(self.mountpoint.anchor)

		raise ValueError('Mountpoint is not specified')

	def is_efi(self) -> bool:
		return PartitionFlag.ESP in self.flags

	def is_xbootldr(self) -> bool:
		return PartitionFlag.XBOOTLDR in self.flags

	def is_boot(self) -> bool:
		if self.mountpoint is not None:
			return self.mountpoint == Path('/boot')
		return False

	def is_root(self) -> bool:
		if self.mountpoint is not None:
			return self.mountpoint == Path('/')
		return any(subvol.is_root() for subvol in self.btrfs_subvols)

	def is_home(self) -> bool:
		if self.mountpoint is not None:
			return self.mountpoint == Path('/home')
		return False

	def is_swap(self) -> bool:
		return self.fs_type == FilesystemType.LINUX_SWAP

	def is_modify(self) -> bool:
		return self.status == ModificationStatus.MODIFY

	def is_delete(self) -> bool:
		return self.status == ModificationStatus.DELETE

	def exists(self) -> bool:
		return self.status == ModificationStatus.EXIST

	def is_exists_or_modify(self) -> bool:
		return self.status in {
			ModificationStatus.EXIST,
			ModificationStatus.DELETE,
			ModificationStatus.MODIFY,
		}

	def is_create_or_modify(self) -> bool:
		return self.status in {
			ModificationStatus.CREATE,
			ModificationStatus.MODIFY,
		}

	@property
	def mapper_name(self) -> str | None:
		if self.is_root():
			return 'root'
		if self.is_home():
			return 'home'
		if self.is_swap():
			return 'swap'
		if self.dev_path:
			return f'{ENC_IDENTIFIER}{self.dev_path.name}'
		return None

	def set_flag(self, flag: PartitionFlag) -> None:
		if flag not in self.flags:
			self.flags.append(flag)

	def invert_flag(self, flag: PartitionFlag) -> None:
		if flag in self.flags:
			self.flags = [f for f in self.flags if f != flag]
		else:
			self.set_flag(flag)

	def json(self) -> _PartitionModificationSerialization:
		# Called for configuration settings
		return {
			'obj_id': self.obj_id,
			'status': self.status.value,
			'type': self.type.value,
			'start': self.start.json(),
			'size': self.length.json(),
			'fs_type': self.fs_type.value if self.fs_type else None,
			'mountpoint': str(self.mountpoint) if self.mountpoint else None,
			'mount_options': self.mount_options,
			'flags': [f.description for f in self.flags],
			'dev_path': str(self.dev_path) if self.dev_path else None,
			'btrfs': [vol.json() for vol in self.btrfs_subvols],
		}

	def table_data(self) -> dict[str, str]:
		# Called for displaying data in table format
		part_mod = {
			'Status': self.status.value,
			'Device': str(self.dev_path) if self.dev_path else '',
			'Type': self.type.value,
			'Start': self.start.format_size(
				Unit.sectors, self.start.sector_size, include_unit=False
			),
			'End': self.end.format_size(
				Unit.sectors, self.start.sector_size, include_unit=False
			),
			'Size': self.length.format_highest(),
			'FS type': self.fs_type.value if self.fs_type else 'Raw',
			'Mountpoint': str(self.mountpoint) if self.mountpoint else '',
			'Mount options': ', '.join(self.mount_options),
			'Flags': ', '.join([f.description for f in self.flags]),
		}

		if self.btrfs_subvols:
			part_mod['Btrfs vol.'] = f'{len(self.btrfs_subvols)} subvolumes'

		return part_mod


class LvmLayoutType(Enum):
	Default = 'default'
	NoHome = 'no_home'

	def display_msg(self) -> str:
		match self:
			case LvmLayoutType.Default:
				return 'Default layout'
			case LvmLayoutType.NoHome:
				return 'Root only'

		raise ValueError(f'Unknown type: {self}')


class _LvmVolumeGroupSerialization(TypedDict):
	name: str
	lvm_pvs: list[str]
	volumes: list[_LvmVolumeSerialization]


@dataclass
class LvmVolumeGroup:
	name: str
	pvs: list[PartitionModification]
	volumes: list[LvmVolume] = field(default_factory=list)

	def json(self) -> _LvmVolumeGroupSerialization:
		return {
			'name': self.name,
			'lvm_pvs': [p.obj_id for p in self.pvs],
			'volumes': [vol.json() for vol in self.volumes],
		}

	@classmethod
	def parse_arg(
		cls,
		arg: _LvmVolumeGroupSerialization,
		disk_config: DiskLayoutConfiguration,
	) -> Self:
		lvm_pvs = [
			part
			for mod in disk_config.device_modifications
			for part in mod.partitions
			if part.obj_id in arg.get('lvm_pvs', [])
		]

		return cls(
			arg['name'],
			lvm_pvs,
			[LvmVolume.parse_arg(vol) for vol in arg['volumes']],
		)


class _LvmVolumeSerialization(TypedDict):
	obj_id: str
	status: str
	name: str
	fs_type: str
	length: _SizeSerialization
	mountpoint: NotRequired[str | None]
	mount_options: list[str]
	btrfs: list[_SubvolumeModificationSerialization]


@dataclass
class LvmVolume:
	status: ModificationStatus
	name: str
	fs_type: FilesystemType
	length: Size
	mountpoint: Path | None
	mount_options: list[str] = field(default_factory=list)
	btrfs_subvols: list[SubvolumeModification] = field(default_factory=list)

	# volume group name
	vg_name: str | None = None
	# mapper device path /dev/<vg>/<vol>
	dev_path: Path | None = None

	# per-instance identity for __hash__ and dict keys, see PartitionModification
	obj_id: str = field(kw_only=True, default_factory=lambda: str(uuid.uuid4()))

	@override
	def __hash__(self) -> int:
		return hash(self.obj_id)

	@property
	def mapper_name(self) -> str | None:
		if self.dev_path:
			return f'{ENC_IDENTIFIER}{self.safe_dev_path.name}'
		return None

	@property
	def mapper_path(self) -> Path:
		if self.mapper_name:
			return Path(f'/dev/mapper/{self.mapper_name}')

		raise ValueError('No mapper path set')

	@property
	def safe_dev_path(self) -> Path:
		if self.dev_path:
			return self.dev_path
		raise ValueError('No device path for volume defined')

	@property
	def safe_fs_type(self) -> FilesystemType:
		if self.fs_type is None:
			raise ValueError('File system type is not set')
		return self.fs_type

	@property
	def relative_mountpoint(self) -> Path:
		# Will return the relative path based on the anchor
		# e.g. Path('/mnt/test') -> Path('mnt/test')
		if self.mountpoint is not None:
			return self.mountpoint.relative_to(self.mountpoint.anchor)

		raise ValueError('Mountpoint is not specified')

	@classmethod
	def parse_arg(cls, arg: _LvmVolumeSerialization) -> Self:
		return cls(
			status=ModificationStatus(arg['status']),
			name=arg['name'],
			fs_type=FilesystemType(arg['fs_type']),
			length=Size.parse_args(arg['length']),
			mountpoint=Path(mountpoint)
			if (mountpoint := arg.get('mountpoint'))
			else None,
			mount_options=arg.get('mount_options', []),
			btrfs_subvols=SubvolumeModification.parse_args(
				arg.get('btrfs', [])
			),
			obj_id=str(arg['obj_id']),
		)

	def json(self) -> _LvmVolumeSerialization:
		return {
			'obj_id': self.obj_id,
			'status': self.status.value,
			'name': self.name,
			'fs_type': self.fs_type.value,
			'length': self.length.json(),
			'mountpoint': str(self.mountpoint) if self.mountpoint else None,
			'mount_options': self.mount_options,
			'btrfs': [vol.json() for vol in self.btrfs_subvols],
		}

	def table_data(self) -> dict[str, str]:
		return {
			'Type': self.status.value,
			'Name': self.name,
			'Size': self.length.format_highest(),
			'FS type': self.fs_type.value,
			'Mountpoint': str(self.mountpoint) if self.mountpoint else '',
			'Mount options': ', '.join(self.mount_options),
			'Btrfs': f'{len(self.btrfs_subvols)} vol',
		}

	def is_modify(self) -> bool:
		return self.status == ModificationStatus.MODIFY

	def exists(self) -> bool:
		return self.status == ModificationStatus.EXIST

	def is_exists_or_modify(self) -> bool:
		return self.status in {
			ModificationStatus.EXIST,
			ModificationStatus.MODIFY,
		}

	def is_create_or_modify(self) -> bool:
		return self.status in {
			ModificationStatus.CREATE,
			ModificationStatus.MODIFY,
		}

	def is_root(self) -> bool:
		if self.mountpoint is not None:
			return Path('/') == self.mountpoint
		return any(subvol.is_root() for subvol in self.btrfs_subvols)


@dataclass
class LvmGroupInfo:
	vg_size: Size
	vg_uuid: str


@dataclass
class LvmVolumeInfo:
	lv_name: str
	vg_name: str
	lv_size: Size


@dataclass
class LvmPVInfo:
	pv_name: Path
	lv_name: str
	vg_name: str


class _LvmConfigurationSerialization(TypedDict):
	config_type: str
	vol_groups: list[_LvmVolumeGroupSerialization]


@dataclass
class LvmConfiguration:
	config_type: LvmLayoutType
	vol_groups: list[LvmVolumeGroup]

	def __post_init__(self) -> None:
		# make sure all volume groups have unique PVs
		pvs = []
		for group in self.vol_groups:
			for pv in group.pvs:
				if pv in pvs:
					raise ValueError(
						'A PV cannot be used in '
						'multiple volume groups'
					)
				pvs.append(pv)

	def json(self) -> _LvmConfigurationSerialization:
		return {
			'config_type': self.config_type.value,
			'vol_groups': [vol_gr.json() for vol_gr in self.vol_groups],
		}

	@classmethod
	def parse_arg(
		cls,
		arg: _LvmConfigurationSerialization,
		disk_config: DiskLayoutConfiguration,
	) -> Self:
		return cls(
			config_type=LvmLayoutType(arg['config_type']),
			vol_groups=[
				LvmVolumeGroup.parse_arg(vol_group, disk_config)
				for vol_group in arg['vol_groups']
			],
		)

	def get_all_pvs(self) -> list[PartitionModification]:
		pvs = []
		for vg in self.vol_groups:
			pvs += vg.pvs

		return pvs

	def get_all_volumes(self) -> list[LvmVolume]:
		volumes = []

		for vg in self.vol_groups:
			volumes += vg.volumes

		return volumes

	def get_root_volume(self) -> LvmVolume | None:
		for vg in self.vol_groups:
			filtered = next(filter(lambda x: x.is_root(), vg.volumes), None)
			if filtered:
				return filtered

		return None


class _BtrfsOptionsSerialization(TypedDict):
	snapshot_config: NotRequired[_SnapshotConfigSerialization | None]


class _SnapshotConfigSerialization(TypedDict):
	type: str


class SnapshotType(Enum):
	Snapper = 'snapper'
	Timeshift = 'timeshift'

	@property
	def packages(self) -> list[str]:
		match self:
			case SnapshotType.Snapper:
				return ['snapper']
			case SnapshotType.Timeshift:
				# timeshift schedules its snapshots through cron
				return ['timeshift', 'cronie']

	def display_name(self) -> str:
		match self:
			case SnapshotType.Snapper:
				return 'Snapper'
			case SnapshotType.Timeshift:
				return 'Timeshift'


# grub integration for either snapshot tool
GRUB_SNAPSHOT_PACKAGES = ['grub-btrfs', 'inotify-tools']


@dataclass
class SnapshotConfig:
	snapshot_type: SnapshotType

	def json(self) -> _SnapshotConfigSerialization:
		return {'type': self.snapshot_type.value}

	@classmethod
	def parse_args(cls, args: _SnapshotConfigSerialization) -> Self:
		return cls(SnapshotType(args['type']))


@dataclass
class BtrfsOptions:
	snapshot_config: SnapshotConfig | None

	def json(self) -> _BtrfsOptionsSerialization:
		return {
			'snapshot_config': self.snapshot_config.json()
			if self.snapshot_config
			else None
		}

	@classmethod
	def parse_arg(cls, arg: _BtrfsOptionsSerialization) -> Self | None:
		if snapshot_args := arg.get('snapshot_config'):
			snapshot_config = SnapshotConfig.parse_args(snapshot_args)
			return cls(snapshot_config)

		debug('btrfs_options has no snapshot_config, snapshots disabled')
		return None


class _DeviceModificationSerialization(TypedDict):
	device: str
	wipe: bool
	# 'gpt' | 'msdos'; absent means host default (GPT on UEFI, MBR on BIOS)
	partition_table: NotRequired[str]
	serial: NotRequired[str]
	partitions: list[_PartitionModificationSerialization]


@dataclass
class DeviceModification:
	device: BDevice
	wipe: bool
	partitions: list[PartitionModification] = field(default_factory=list)
	partition_table: PartitionTable | None = None

	@property
	def device_path(self) -> Path:
		return self.device.device_info.path

	def using_gpt(self, partition_table: PartitionTable) -> bool:
		if self.wipe:
			return (self.partition_table or partition_table).is_gpt()

		is_gpt: bool = self.device.disk.type == PartitionTable.GPT.value
		return is_gpt

	def add_partition(self, partition: PartitionModification) -> None:
		self.partitions.append(partition)

	def get_efi_partition(self) -> PartitionModification | None:
		filtered = filter(
			lambda x: x.is_efi() and x.mountpoint and not x.is_delete(),
			self.partitions,
		)
		return next(filtered, None)

	def get_boot_partition(self) -> PartitionModification | None:
		filtered = filter(
			lambda x: x.is_boot() and x.mountpoint and not x.is_delete(),
			self.partitions,
		)
		return next(filtered, None)

	def get_root_partition(self) -> PartitionModification | None:
		filtered = filter(
			lambda x: x.is_root() and not x.is_delete(), self.partitions
		)
		return next(filtered, None)

	def json(self) -> _DeviceModificationSerialization:
		# Called when generating configuration files
		config: _DeviceModificationSerialization = {
			'device': str(self.device.device_info.path),
			'wipe': self.wipe,
			'partitions': [p.json() for p in self.partitions],
		}
		if self.partition_table:
			config['partition_table'] = self.partition_table.value
		if self.device.device_info.serial:
			config['serial'] = self.device.device_info.serial
		return config


class EncryptionType(StrEnum):
	NO_ENCRYPTION = auto()
	LUKS = auto()
	LVM_ON_LUKS = auto()
	LUKS_ON_LVM = auto()

	@classmethod
	def _encryption_type_mapper(cls) -> dict[str, EncryptionType]:
		return {
			'No Encryption': cls.NO_ENCRYPTION,
			'LUKS': cls.LUKS,
			'LVM on LUKS': cls.LVM_ON_LUKS,
			'LUKS on LVM': cls.LUKS_ON_LVM,
		}

	def type_to_text(self) -> str:
		mapping = self._encryption_type_mapper()
		type_to_text = {enctype: text for text, enctype in mapping.items()}
		return type_to_text[self]


@dataclass
class Fido2Device:
	path: Path
	manufacturer: str
	product: str


class _DiskEncryptionSerialization(TypedDict):
	encryption_type: str
	encryption_password: NotRequired[str]
	partitions: NotRequired[list[str]]
	lvm_volumes: NotRequired[list[str]]
	iter_time: NotRequired[int]
	pbkdf: NotRequired[str]
	cipher: NotRequired[str]
	auto_unlock_root: NotRequired[bool]


@dataclass
class DiskEncryption:
	encryption_type: EncryptionType = EncryptionType.NO_ENCRYPTION
	encryption_password: Password | None = None
	partitions: list[PartitionModification] = field(default_factory=list)
	lvm_volumes: list[LvmVolume] = field(default_factory=list)
	iter_time: int = DEFAULT_ITER_TIME
	pbkdf: LuksPbkdf = LuksPbkdf.Argon2id
	cipher: EncryptionCipher | None = None
	auto_unlock_root: bool = False
	fido2_device: Fido2Device | None = None

	def __post_init__(self) -> None:
		if (
			self.encryption_type
			in {EncryptionType.LUKS, EncryptionType.LVM_ON_LUKS}
			and not self.partitions
		):
			raise ValueError(
				'Luks or LvmOnLuks encryption require '
				'partitions to be defined'
			)

		if (
			self.encryption_type == EncryptionType.LUKS_ON_LVM
			and not self.lvm_volumes
		):
			raise ValueError(
				'LuksOnLvm encryption require LMV volumes to be defined'
			)

	def _is_root_encrypted(self) -> bool:
		# Check if root partition/volume is in the encrypted set.
		return any(p.mountpoint == Path('/') for p in self.partitions) or any(
			v.mountpoint == Path('/') for v in self.lvm_volumes
		)

	@classmethod
	def from_pre_mounted(cls, mods: list[DeviceModification]) -> Self | None:
		parts = [p for m in mods for p in m.partitions if p.luks_mapper]
		# no password on purpose: sd-encrypt/crypttab prompt at boot
		return cls(EncryptionType.LUKS, partitions=parts) if parts else None

	def is_pre_mounted(self) -> bool:
		return bool(self.partitions) and all(
			p.luks_mapper for p in self.partitions
		)

	def should_generate_encryption_file(
		self, dev: PartitionModification | LvmVolume
	) -> bool:
		# Don't generate keyfiles on unencrypted root - they'd be exposed
		# See: https://github.com/archlinux/archinstall/issues/1856
		if not self._is_root_encrypted():
			return False
		if isinstance(dev, PartitionModification):
			return dev in self.partitions and dev.mountpoint != Path('/')
		return dev in self.lvm_volumes and dev.mountpoint != Path('/')

	def encrypted_dev_paths(self) -> list[Path]:
		# the LUKS containers a keyslot is added to: partitions for LUKS and
		# LVM-on-LUKS, the volumes for LUKS-on-LVM
		match self.encryption_type:
			case EncryptionType.LUKS | EncryptionType.LVM_ON_LUKS:
				return [p.safe_dev_path for p in self.partitions]
			case EncryptionType.LUKS_ON_LVM:
				return [v.safe_dev_path for v in self.lvm_volumes]
			case EncryptionType.NO_ENCRYPTION:
				return []

	@classmethod
	def validate_enc(
		cls,
		modifications: list[DeviceModification],
		lvm_config: LvmConfiguration | None = None,
	) -> bool:
		partitions = [part for mod in modifications for part in mod.partitions]

		# assume one boot and at least 2 additional
		return not (len(partitions) > 2 and lvm_config)

	@classmethod
	def parse_arg(
		cls,
		arg: _DiskEncryptionSerialization,
		disk_config: DiskLayoutConfiguration,
	) -> Self:
		encryption_type = EncryptionType(arg['encryption_type'])

		password: Password | None = None
		if plaintext := arg.get('encryption_password'):
			password = Password(plaintext=plaintext)
		if encryption_type != EncryptionType.NO_ENCRYPTION and password is None:
			raise ValueError(
				'disk_encryption needs encryption_password '
				'(unattended has nobody to prompt)'
			)

		part_ids = arg.get('partitions', [])
		partitions = [
			p
			for mod in disk_config.device_modifications
			for p in mod.partitions
			if p.obj_id in part_ids
		]
		if len(partitions) != len(part_ids):
			raise ValueError(
				'disk_encryption.partitions contains obj_ids '
				'not present in device_modifications'
			)

		vol_ids = arg.get('lvm_volumes', [])
		volumes = [
			v
			for v in (
				disk_config.lvm_config.get_all_volumes()
				if disk_config.lvm_config
				else []
			)
			if v.obj_id in vol_ids
		]
		if len(volumes) != len(vol_ids):
			raise ValueError(
				'disk_encryption.lvm_volumes contains '
				'obj_ids not present in lvm_config'
			)

		return cls(
			encryption_type=encryption_type,
			encryption_password=password,
			partitions=partitions,
			lvm_volumes=volumes,
			iter_time=arg.get('iter_time', DEFAULT_ITER_TIME),
			pbkdf=LuksPbkdf(arg.get('pbkdf', LuksPbkdf.Argon2id.value)),
			cipher=EncryptionCipher(cipher)
			if (cipher := arg.get('cipher'))
			else None,
			auto_unlock_root=arg.get('auto_unlock_root', False),
		)


@dataclass
class LsblkInfo:
	name: str
	path: Path
	pkname: str | None
	log_sec: int
	size: Size
	pttype: str | None
	ptuuid: str | None
	rota: bool
	ro: bool
	tran: str | None
	partn: int | None
	partuuid: str | None
	parttype: str | None
	uuid: str | None
	fstype: str | None
	fsver: str | None
	fsavail: int | None
	fsuse_percentage: str | None
	type: str | None  # may be None for strange behavior with md devices
	mountpoint: Path | None
	mountpoints: list[Path]
	fsroots: list[Path]
	children: list[LsblkInfo] = field(default_factory=list)
	serial: str | None = None

	@classmethod
	def from_dict(cls, data: dict[str, Any]) -> Self:
		log_sec = data.get('log-sec', 512)
		sector_size = SectorSize(log_sec, Unit.B)
		size = Size(data.get('size', 0), Unit.B, sector_size)
		# lsblk emits mountpoints/fsroots as parallel arrays (one entry
		# per mount); filter pairwise so fsroot→mountpoint zips stay
		# aligned (a swapfile on a btrfs subvol reports mountpoint [SWAP]
		# with a real fsroot). zip_longest: saved configs/fixtures may
		# omit the fsroots column entirely.
		mount_pairs = [
			(m, f)
			for m, f in zip_longest(
				data.get('mountpoints', []), data.get('fsroots', [])
			)
			if m is not None and m != '[SWAP]'
		]
		mountpoints = [Path(m) for m, _ in mount_pairs]
		fsroots = [Path(f) for _, f in mount_pairs if f is not None]
		children: list[LsblkInfo] = [
			LsblkInfo.from_dict(c) for c in data.get('children', [])
		]

		return cls(
			name=data['name'],
			path=Path(data['path']),
			pkname=data.get('pkname'),
			log_sec=log_sec,
			size=size,
			pttype=data.get('pttype'),
			ptuuid=data.get('ptuuid'),
			rota=data.get('rota', False),
			ro=data.get('ro', False),
			tran=data.get('tran'),
			partn=data.get('partn'),
			partuuid=data.get('partuuid'),
			parttype=data.get('parttype'),
			uuid=data.get('uuid'),
			fstype=data.get('fstype'),
			fsver=data.get('fsver'),
			fsavail=data.get('fsavail'),
			fsuse_percentage=data.get('fsuse%'),
			type=data.get('type'),
			mountpoint=Path(data['mountpoint'])
			if data.get('mountpoint') and data['mountpoint'] != '[SWAP]'
			else None,
			mountpoints=mountpoints,
			fsroots=fsroots,
			children=children,
			serial=data.get('serial'),
		)

	def to_json(self) -> str:
		return json.dumps(self.to_dict(), indent=4)

	def to_dict(self) -> dict[str, Any]:
		return {
			'name': self.name,
			'path': str(self.path),
			'pkname': self.pkname,
			'log-sec': self.log_sec,
			'size': self.size.format_size(Unit.MiB),
			'pttype': self.pttype,
			'ptuuid': self.ptuuid,
			'rota': self.rota,
			'ro': self.ro,
			'tran': self.tran,
			'partn': self.partn,
			'partuuid': self.partuuid,
			'parttype': self.parttype,
			'uuid': self.uuid,
			'fstype': self.fstype,
			'fsver': self.fsver,
			'fsavail': self.fsavail,
			'fsuse%': self.fsuse_percentage,
			'type': self.type,
			'mountpoint': str(self.mountpoint) if self.mountpoint else None,
			'mountpoints': [str(m) for m in self.mountpoints],
			'fsroots': [str(f) for f in self.fsroots],
			'children': [c.to_dict() for c in self.children],
			'serial': self.serial,
		}

	@classmethod
	def fields(cls) -> list[str]:
		# Fields expected by lsblk --output
		return [
			'name',
			'path',
			'pkname',
			'log-sec',
			'size',
			'pttype',
			'ptuuid',
			'rota',
			'ro',
			'tran',
			'partn',
			'partuuid',
			'parttype',
			'uuid',
			'fstype',
			'fsver',
			'fsavail',
			'fsuse%',
			'type',
			'mountpoint',
			'mountpoints',
			'fsroots',
			'serial',
		]


@dataclass
class LsblkOutput:
	blockdevices: list[LsblkInfo]

	@classmethod
	def from_json(cls, data: str) -> LsblkOutput:
		parsed = json.loads(data)
		devices = [
			LsblkInfo.from_dict(d) for d in parsed.get('blockdevices', [])
		]
		return cls(blockdevices=devices)

	def to_json(self) -> str:
		return json.dumps(
			{'blockdevices': [d.to_dict() for d in self.blockdevices]},
			indent=4,
		)
