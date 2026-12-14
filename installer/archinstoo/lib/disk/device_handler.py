import os
import time
from pathlib import Path
from shutil import which
from typing import TYPE_CHECKING

# optional: scripts that never touch disk state import this module
# through installer; only actually constructing a DeviceHandler needs pyparted
try:
	from parted import (
		Device,
		Disk,
		DiskException,
		FileSystem,
		Geometry,
		IOException,
		Partition,
		PartitionException,
		freshDisk,
		getAllDevices,
		getDevice,
		newDisk,
	)

	_HAS_PARTED = True
except ModuleNotFoundError:
	_HAS_PARTED = False

from archinstoo.lib.command import SysCommand, SysCommandWorker
from archinstoo.lib.exceptions import (
	DiskError,
	RequirementError,
	SysCallError,
	UnknownFilesystemFormatError,
)
from archinstoo.lib.hardware import SysInfo
from archinstoo.lib.models.device import (
	DEFAULT_ITER_TIME,
	BDevice,
	BtrfsMountOption,
	DeviceModification,
	DiskEncryption,
	EncryptionCipher,
	FilesystemType,
	LsblkInfo,
	LuksPbkdf,
	LvmVolume,
	ModificationStatus,
	PartitionFlag,
	PartitionGUID,
	PartitionModification,
	PartitionTable,
	PartitionType,
	Size,
	SubvolumeModification,
	Unit,
	_BtrfsSubvolumeInfo,
	_DeviceInfo,
	_PartitionInfo,
)
from archinstoo.lib.output import debug, error, info

from .lsblk import find_lsblk_info, get_all_lsblk_info, get_lsblk_info
from .luks import Luks2, unlock_luks2_dev
from .utils import mount, umount

if TYPE_CHECKING:
	from collections.abc import Iterable

	from archinstoo.lib.models.users import Password


# mounts the running system cannot lose; wiping /home still deserves a
# warning, not a refusal
_HOST_MOUNTPOINTS = frozenset(
	Path(p) for p in ('/', '/usr', '/var', '/boot', '/efi', '/boot/efi')
)


def host_mounts(lsblk_info: LsblkInfo) -> list[Path]:
	# https://github.com/archlinux/archinstall/issues/4275
	held = [m for m in lsblk_info.mountpoints if m in _HOST_MOUNTPOINTS]
	# mappers/LVs hold the mount, not the partition
	for child in lsblk_info.children:
		held += host_mounts(child)
	return held


def stacked_mounts(lsblk_info: LsblkInfo) -> list[Path]:
	# mounted mappers/LVs above the disk's partitions, innermost first:
	# umount on a partition never sees them, and a mounted LV keeps its VG
	# from deactivating before the wipe
	nodes: list[Path] = []
	for child in lsblk_info.children:
		nodes += stacked_mounts(child)
		if child.type not in {'disk', 'part'} and child.mountpoints:
			nodes.append(child.path)
	return nodes


def luks_child_mount(lsblk_info: LsblkInfo, base_mountpoint: Path) -> LsblkInfo | None:
	# lsblk hangs fs and mountpoint on the dm-crypt child, the partition shows none
	# https://github.com/archlinux/archinstall/issues/4182
	for child in lsblk_info.children:
		if child.type == 'crypt' and any(
			m.is_relative_to(base_mountpoint) for m in child.mountpoints
		):
			return child
	return None


def _normalize_lsblk_fstype(lsblk_info: LsblkInfo) -> str:
	# lsblk names two filesystems differently from parted and the enum.
	# Compare lowercased, return the original: the enum spells crypto_LUKS
	# in lsblk's own casing, and lsblk is the only source that reports it
	raw = lsblk_info.fstype or ''
	fs_type = raw.lower()

	# Every FAT width reports as vfat, with the width in fsver (FAT12/16/32).
	# Missing fsver falls back to FAT32: what an ESP nearly always is, and all
	# widths mount through the same vfat driver regardless.
	if fs_type == 'vfat':
		return (lsblk_info.fsver or 'FAT32').lower()

	# lsblk says swap, parted and the enum say linux-swap
	if fs_type == 'swap':
		return FilesystemType.LINUX_SWAP.value

	return raw


def _dm_name(dm: Path) -> str:
	return (dm / 'dm' / 'name').read_text().strip()


class DeviceHandler:
	_TMP_BTRFS_MOUNT = Path('/mnt/arch_btrfs')

	def __init__(self) -> None:
		if not _HAS_PARTED:
			raise RequirementError(
				'python-pyparted is required for disk operations'
			)
		self._devices: dict[Path, BDevice] = {}
		self._partition_table = (
			PartitionTable.GPT if SysInfo.has_uefi() else PartitionTable.MBR
		)
		self.load_devices()

	@property
	def devices(self) -> list[BDevice]:
		return list(self._devices.values())

	@property
	def partition_table(self) -> PartitionTable:
		return self._partition_table

	def load_devices(self) -> None:
		block_devices = {}

		self.udev_sync()
		all_lsblk_info = get_all_lsblk_info()
		devices = getAllDevices()
		devices.extend(self.get_loop_devices())

		for device in devices:
			# lsblk's tree hangs an md array under its member
			# partitions, so an array never shows up among the top-level
			# nodes; ask for it by path
			dev_lsblk_info = find_lsblk_info(
				device.path, all_lsblk_info
			) or self._lsblk_info(device.path)

			if not dev_lsblk_info:
				debug(f'Device lsblk info not found: {device.path}')
				continue

			# nothing installs onto these: optical drives (an empty one
			# reports RO=0), the live medium's read-only squashfs loop,
			# whose mount sits outside the bootstrap root, and zram (RAM
			# backed, lsblk calls it a plain disk)
			if (
				dev_lsblk_info.type == 'rom'
				or dev_lsblk_info.ro
				or dev_lsblk_info.name.startswith('zram')
			):
				continue

			try:
				disk = (
					newDisk(device)
					if dev_lsblk_info.pttype
					else freshDisk(
						device, self.partition_table.value
					)
				)
			except DiskException as err:
				debug(f'Unable to get disk from {device.path}: {err}')
				continue

			device_info = _DeviceInfo.from_disk(
				disk, serial=dev_lsblk_info.serial
			)
			partition_infos = []

			for partition in disk.partitions:
				lsblk_info = find_lsblk_info(
					partition.path, dev_lsblk_info.children
				)

				if not lsblk_info:
					debug(
						'Partition lsblk info not '
						f'found: {partition.path}'
					)
					continue

				fs_type = self._determine_fs_type(partition, lsblk_info)
				subvol_infos = []

				if fs_type == FilesystemType.BTRFS:
					subvol_infos = self.get_btrfs_info(
						partition.path, lsblk_info
					)

				partition_infos.append(
					_PartitionInfo.from_partition(
						partition,
						lsblk_info,
						fs_type,
						subvol_infos,
					),
				)

			block_device = BDevice(disk, device_info, partition_infos)
			block_devices[block_device.device_info.path] = block_device

		self._devices = block_devices

	@staticmethod
	def _lsblk_info(dev_path: Path | str) -> LsblkInfo | None:
		try:
			return get_lsblk_info(dev_path)
		except DiskError as err:
			debug(f'lsblk has nothing for {dev_path}: {err}')
			return None

	# instance method on purpose: touches parted (getDevice/IOException), and
	# only __init__ enforces _HAS_PARTED. As a staticmethod it was reachable
	# as DeviceHandler.get_loop_devices() with no instance, bypassing that.
	def get_loop_devices(self) -> list[Device]:
		devices = []

		try:
			loop_devices = SysCommand(['losetup', '-a'])
		except SysCallError as err:
			debug(f'Failed to get loop devices: {err}')
		else:
			for ld_info in str(loop_devices).splitlines():
				try:
					loop_device_path, _ = ld_info.split(
						':', maxsplit=1
					)
				except ValueError:
					continue

				try:
					loop_device = getDevice(loop_device_path)
				except IOException as err:
					debug(f'Failed to get loop device: {err}')
				else:
					devices.append(loop_device)

		return devices

	def _determine_fs_type(
		self,
		partition: Partition,
		lsblk_info: LsblkInfo | None = None,
	) -> FilesystemType | None:
		if partition.fileSystem:
			fs_type = partition.fileSystem.type
			source = 'parted'
			if fs_type == FilesystemType.LINUX_SWAP.parted_value:
				return FilesystemType.LINUX_SWAP
		elif lsblk_info is not None and lsblk_info.fstype:
			fs_type = _normalize_lsblk_fstype(lsblk_info)
			source = 'lsblk'
		else:
			return None

		try:
			return FilesystemType(fs_type)
		except ValueError:
			# fs we detect but do not manage (hfs+, apfs, zfs...). Log the
			# value, not the parted repr: the repr buries the type under
			# object addresses and the lsblk branch used to report the
			# unrelated fileSystem=None.
			debug(
				f'Unsupported filesystem on {partition.path} '
				f'({source}): {fs_type}'
			)

		return None

	def get_device(self, path: Path) -> BDevice | None:
		return self._devices.get(path, None)

	def get_btrfs_info(
		self,
		dev_path: Path | str,
		lsblk_info: LsblkInfo | None = None,
	) -> list[_BtrfsSubvolumeInfo]:
		if not lsblk_info:
			lsblk_info = get_lsblk_info(dev_path)

		subvol_infos: list[_BtrfsSubvolumeInfo] = []

		if not lsblk_info.mountpoint:
			try:
				mount(
					dev_path,
					self._TMP_BTRFS_MOUNT,
					create_target_mountpoint=True,
				)
			except SysCallError, DiskError:
				debug(
					f'Failed to mount {dev_path} for '
					'btrfs inspection, skipping'
				)
				return subvol_infos
			mountpoint = self._TMP_BTRFS_MOUNT
		else:
			# when multiple subvolumes are mounted then the lsblk output may
			# look like so we'll determine the minimum common path and
			# assume that's the root
			try:
				common_path = os.path.commonpath(lsblk_info.mountpoints)
			except ValueError:
				return subvol_infos

			mountpoint = Path(common_path)

		try:
			result = SysCommand(
				['btrfs', 'subvolume', 'list', str(mountpoint)]
			).decode()
		except SysCallError as err:
			debug(f'Failed to read btrfs subvolume information: {err}')
			return subvol_infos

		# It is assumed that lsblk will contain the fields as
		# "mountpoints": ["/mnt/archinstall/log", "/mnt/archinstall/home",
		# "/mnt/archinstall", ...] "fsroots": ["/@log", "/@home", "/@"...] we'll
		# thereby map the fsroot, which are the mounted filesystem roots to the
		# corresponding mountpoints
		btrfs_subvol_info = dict(
			zip(lsblk_info.fsroots, lsblk_info.mountpoints, strict=True)
		)

		# ID 256 gen 16 top level 5 path @
		for line in result.splitlines():
			# expected output format:
			# ID 257 gen 8 top level 5 path @home
			# split on the field name, a subvolume name can hold spaces
			name = Path(line.split(' path ', maxsplit=1)[-1])
			sub_vol_mountpoint = btrfs_subvol_info.get('/' / name)
			subvol_infos.append(
				_BtrfsSubvolumeInfo(name, sub_vol_mountpoint)
			)

		if not lsblk_info.mountpoint:
			umount(dev_path)

		return subvol_infos

	def format(
		self,
		fs_type: FilesystemType,
		path: Path,
		additional_parted_options: list[str] | None = None,
	) -> None:
		if additional_parted_options is None:
			additional_parted_options = []

		mkfs_type = fs_type.value
		command = None
		options = []

		match fs_type:
			case FilesystemType.BTRFS | FilesystemType.XFS:
				# Force overwrite
				options.append('-f')
			case FilesystemType.F2FS:
				options.append('-f')
				options.extend(('-O', 'extra_attr'))
			case (
				FilesystemType.EXT2
				| FilesystemType.EXT3
				| FilesystemType.EXT4
			):
				# Force create
				options.append('-F')
			case _ if fs_type.is_fat():
				mkfs_type = 'fat'
				# Set FAT size
				options.extend(
					('-F', fs_type.value.removeprefix(mkfs_type))
				)
			case FilesystemType.LINUX_SWAP:
				command = 'mkswap'
			case _:
				raise UnknownFilesystemFormatError(
					f'Filetype "{fs_type.value}" is not supported'
				)

		if not command:
			command = f'mkfs.{mkfs_type}'

		cmd = [command, *options, *additional_parted_options, str(path)]

		debug('Formatting filesystem:', ' '.join(cmd))

		try:
			SysCommand(cmd)
		except SysCallError as err:
			msg = (
				f'Could not format {path} with {fs_type.value}: '
				f'{err.message}'
			)
			error(msg)
			raise DiskError(msg) from err

	def encrypt(
		self,
		dev_path: Path,
		mapper_name: str | None,
		enc_password: Password | None,
		lock_after_create: bool = True,
		iter_time: int = DEFAULT_ITER_TIME,
		pbkdf_memory: int | None = None,
		pbkdf: LuksPbkdf = LuksPbkdf.Argon2id,
		cipher: EncryptionCipher | None = None,
	) -> Luks2:
		luks_handler = Luks2(
			dev_path,
			mapper_name=mapper_name,
			password=enc_password,
		)

		key_file = luks_handler.encrypt(
			iter_time=iter_time,
			pbkdf_memory=pbkdf_memory,
			pbkdf=pbkdf,
			cipher=cipher,
		)

		self.udev_sync()

		luks_handler.unlock(key_file=key_file)

		if not luks_handler.mapper_dev:
			raise DiskError('Failed to unlock luks device')

		if lock_after_create:
			debug(f'luks2 locking device: {dev_path}')
			luks_handler.lock()

		return luks_handler

	def format_encrypted(
		self,
		dev_path: Path,
		mapper_name: str | None,
		fs_type: FilesystemType,
		enc_conf: DiskEncryption,
		pbkdf_memory: int | None = None,
		iter_time: int | None = None,
	) -> None:
		if not enc_conf.encryption_password:
			raise ValueError('No encryption password provided')

		luks_handler = Luks2(
			dev_path,
			mapper_name=mapper_name,
			password=enc_conf.encryption_password,
		)

		key_file = luks_handler.encrypt(
			iter_time=iter_time or enc_conf.iter_time,
			pbkdf_memory=pbkdf_memory,
			pbkdf=enc_conf.pbkdf,
			cipher=enc_conf.cipher,
		)

		self.udev_sync()

		luks_handler.unlock(key_file=key_file)

		if not luks_handler.mapper_dev:
			raise DiskError('Failed to unlock luks device')

		info(f'luks2 formatting mapper dev: {luks_handler.mapper_dev}')
		self.format(fs_type, luks_handler.mapper_dev)

		info(f'luks2 locking device: {dev_path}')
		luks_handler.lock()

	def lvm_vg_deactivate(self, vg_name: str) -> None:
		cmd = f'vgchange -an {vg_name}'

		debug(f'Deactivating VG: {cmd}')
		# no dmsetup fallback by VG name: a host VG of the same name would
		# lose its live LVs. partition() clears target mappers via sysfs
		try:
			SysCommand(cmd)
		except SysCallError as err:
			debug(f'Could not deactivate VG {vg_name}: {err}')

	def lvm_deactivate_vgs_on_device(self, device: BDevice) -> None:
		# lvm2 is optional on an H2T host; without it no VG can be active
		if not which('pvs'):
			debug('pvs not found, skipping LVM teardown')
			return
		try:
			result = SysCommand('pvs --noheadings -o vg_name,pv_name')
		except SysCallError:
			return

		for vg_name in self.vgs_on_device(
			result.decode(), device.device_info.path
		):
			debug(f'Found LVM VG {vg_name} on {device.device_info.path}')
			self.lvm_vg_deactivate(vg_name)

	@classmethod
	def paths_on_device(
		cls, device_path: Path, sysfs: Path = Path('/sys/block')
	) -> set[str]:
		# the disk, its partitions and the mappers stacked on them (a PV can
		# be any of these: LVM on LUKS). sysfs, not partition_infos: that
		# one is stale once a new table is committed
		disk = sysfs / device_path.name
		on_disk = {f'/dev/{device_path.name}'}
		on_disk |= {f'/dev/{p.name}' for p in disk.glob(f'{device_path.name}*')}
		on_disk |= {
			f'/dev/mapper/{name}'
			for name in cls.dm_names_on_device(device_path, sysfs)
		}
		return on_disk

	@classmethod
	def vgs_on_device(
		cls, pvs_out: str, device_path: Path, sysfs: Path = Path('/sys/block')
	) -> list[str]:
		on_disk = cls.paths_on_device(device_path, sysfs)
		vgs: list[str] = []
		for line in pvs_out.splitlines():
			match line.split():
				case [vg_name, pv_path] if pv_path in on_disk:
					if vg_name not in vgs:
						vgs.append(vg_name)
		return vgs

	@classmethod
	def paths_on_targets(
		cls, device_paths: Iterable[Path], sysfs: Path = Path('/sys/block')
	) -> set[str]:
		on_targets: set[str] = set()
		for path in device_paths:
			on_targets |= cls.paths_on_device(path, sysfs)
		return on_targets

	@classmethod
	def foreign_vgs(
		cls,
		pvs_out: str,
		device_paths: Iterable[Path],
		sysfs: Path = Path('/sys/block'),
	) -> set[str]:
		# VGs with a PV off the target disks: the host's own, or another
		# disk's. Reusing such a name makes every by-name lvm call ambiguous
		on_targets = cls.paths_on_targets(device_paths, sysfs)
		vgs: set[str] = set()
		for line in pvs_out.splitlines():
			match line.split():
				case [vg_name, pv_path] if pv_path not in on_targets:
					vgs.add(vg_name)
		return vgs

	def lvm_check_vg_names(
		self, vg_names: Iterable[str], device_paths: Iterable[Path]
	) -> None:
		if not which('pvs'):
			return
		try:
			out = SysCommand('pvs --noheadings -o vg_name,pv_name').decode()
		except SysCallError:
			return
		if taken := sorted(set(vg_names) & self.foreign_vgs(out, device_paths)):
			name = ', '.join(taken)
			raise DiskError(
				f'LVM volume group {name} is already in use outside '
				'the target disk, pick another name'
			)

	@classmethod
	def foreign_mappers(
		cls, device_paths: Iterable[Path], sysfs: Path = Path('/sys/block')
	) -> set[str]:
		on_targets = cls.paths_on_targets(device_paths, sysfs)
		return {
			name
			for dm in sysfs.glob('dm-*')
			if f'/dev/mapper/{(name := _dm_name(dm))}' not in on_targets
		}

	def luks_check_mapper_names(
		self, names: Iterable[str], device_paths: Iterable[Path]
	) -> None:
		# a LUKS root opens as `root`: on H2T from a host whose own root
		# mapper has that name, cryptsetup open fails only after the wipe
		if taken := sorted(set(names) & self.foreign_mappers(device_paths)):
			name = ', '.join(taken)
			raise DiskError(
				f'LUKS mapper {name} is already open outside '
				'the target disk'
			)

	def lvm_vol_reduce(self, vol_path: Path, amount: Size) -> None:
		val = amount.format_size(Unit.B, include_unit=False)
		cmd = f'lvreduce -L -{val}B {vol_path}'

		debug(f'Reducing LVM volume size: {cmd}')
		SysCommand(cmd)

	def lvm_pv_create(self, pvs: Iterable[Path]) -> None:
		pvs_str = ' '.join(str(pv) for pv in pvs)
		# Signatures are already wiped by wipefs, -f is just for safety
		cmd = f'pvcreate -f --yes {pvs_str}'
		# note flags used in scripting
		debug(f'Creating LVM PVS: {cmd}')
		SysCommand(cmd)

		# Sync with udev to ensure the PVs are visible
		self.udev_sync()

	def lvm_vg_create(self, pvs: Iterable[Path], vg_name: str) -> None:
		pvs_str = ' '.join(str(pv) for pv in pvs)
		cmd = f'vgcreate --yes --force {vg_name} {pvs_str}'

		debug(f'Creating LVM group: {cmd}')
		SysCommand(cmd)

		# Sync with udev to ensure the VG is visible
		self.udev_sync()

	def lvm_vol_create(
		self, vg_name: str, volume: LvmVolume, offset: Size | None = None
	) -> None:
		length = volume.length - offset if offset is not None else volume.length

		length_str = length.format_size(Unit.B, include_unit=False)
		cmd = f'lvcreate --yes -L {length_str}B {vg_name} -n {volume.name}'

		debug(f'Creating volume: {cmd}')

		worker = SysCommandWorker(cmd)
		worker.poll()
		worker.write(b'y\n', line_ending=False)

		volume.vg_name = vg_name
		volume.dev_path = Path(f'/dev/{vg_name}/{volume.name}')

	def _setup_partition(
		self,
		part_mod: PartitionModification,
		block_device: BDevice,
		disk: Disk,
		requires_delete: bool,
	) -> None:
		# when we require a delete and the partition to be (re)created
		# already exists then we have to delete it first
		if requires_delete and part_mod.status in {
			ModificationStatus.MODIFY,
			ModificationStatus.DELETE,
		}:
			info(f'Delete existing partition: {part_mod.safe_dev_path}')
			# resolve on the disk being committed: cached partition
			# objects can belong to another Disk instance and parted
			# refuses cross-disk deletes
			partition = disk.getPartitionByPath(str(part_mod.safe_dev_path))

			if not partition:
				raise DiskError(
					'No partition for dev path found: '
					f'{part_mod.safe_dev_path}'
				)

			disk.deletePartition(partition)

		if part_mod.status == ModificationStatus.DELETE:
			return

		start_sector = part_mod.start.convert(
			Unit.sectors,
			block_device.device_info.sector_size,
		)

		length_sector = part_mod.length.convert(
			Unit.sectors,
			block_device.device_info.sector_size,
		)

		geometry = Geometry(
			device=block_device.disk.device,
			start=start_sector.value,
			length=length_sector.value,
		)

		if part_mod.fs_type == FilesystemType.LVM:
			# LVM PV: create a raw partition, no parted filesystem
			# signature; pvcreate handles it
			fs_value: str | None = None
		else:
			fs_value = (
				part_mod.fs_type.parted_value
				if part_mod.fs_type
				else None
			)
		filesystem = (
			FileSystem(type=fs_value, geometry=geometry)
			if fs_value
			else None
		)

		partition = Partition(
			disk=disk,
			type=part_mod.type.get_partition_code(),
			fs=filesystem,
			geometry=geometry,
		)

		for flag in part_mod.flags:
			partition.setFlag(flag.flag_id)

		debug(f'\tType: {part_mod.type.value}')
		debug(f'\tFilesystem: {fs_value}')
		debug(
			f'\tGeometry: {start_sector.value} start sector, '
			f'{length_sector.value} length'
		)

		try:
			disk.addPartition(
				partition=partition,
				constraint=disk.device.optimalAlignedConstraint,
			)
		except PartitionException as ex:
			raise DiskError(
				'Unable to add partition, most likely due '
				f'to overlapping sectors: {ex}'
			) from ex

		if disk.type == PartitionTable.GPT.value:
			if part_mod.is_root():
				root_guid = PartitionGUID.linux_root(SysInfo.arch())
				partition.type_uuid = root_guid.bytes
			elif (
				PartitionFlag.LINUX_HOME not in part_mod.flags
				and part_mod.is_home()
			):
				partition.setFlag(PartitionFlag.LINUX_HOME.flag_id)

		# the partition has a path now that it has been added
		part_mod.dev_path = Path(partition.path)

	def fetch_part_info(self, path: Path) -> LsblkInfo:
		lsblk_info = get_lsblk_info(path)
		# lsblk reads the udev db, which can lag mkfs where settle is a no-op
		deadline = time.monotonic() + 5
		while not all((lsblk_info.partn, lsblk_info.partuuid, lsblk_info.uuid)):
			if time.monotonic() >= deadline:
				break
			time.sleep(0.1)
			lsblk_info = get_lsblk_info(path)

		if not lsblk_info.partn:
			debug(
				'Unable to determine new partition number: '
				f'{path}\n{lsblk_info}'
			)
			raise DiskError(
				f'Unable to determine new partition number: {path}'
			)

		if not lsblk_info.partuuid:
			debug(
				'Unable to determine new partition uuid: '
				f'{path}\n{lsblk_info}'
			)
			raise DiskError(
				f'Unable to determine new partition uuid: {path}'
			)

		if not lsblk_info.uuid:
			debug(f'Unable to determine new uuid: {path}\n{lsblk_info}')
			raise DiskError(f'Unable to determine new uuid: {path}')

		debug(f'partition information found for {path}: {lsblk_info.to_json()}')

		return lsblk_info

	def create_lvm_btrfs_subvolumes(
		self,
		path: Path,
		btrfs_subvols: list[SubvolumeModification],
		mount_options: list[str],
	) -> None:
		info(f'Creating subvolumes: {path}')

		mount(path, self._TMP_BTRFS_MOUNT, create_target_mountpoint=True)

		for sub_vol in sorted(btrfs_subvols, key=lambda x: x.name):
			debug(f'Creating subvolume: {sub_vol.name}')

			subvol_path = self._TMP_BTRFS_MOUNT / sub_vol.name

			SysCommand(
				['btrfs', 'subvolume', 'create', '-p', str(subvol_path)]
			)

			if BtrfsMountOption.nodatacow.value in mount_options:
				try:
					SysCommand(['chattr', '+C', str(subvol_path)])
				except SysCallError as err:
					raise DiskError(
						'Could not set nodatacow attribute at '
						f'{subvol_path}: {err}'
					) from err

			if BtrfsMountOption.compress.value in mount_options:
				try:
					SysCommand(['chattr', '+c', str(subvol_path)])
				except SysCallError as err:
					raise DiskError(
						'Could not set compress '
						f'attribute at {subvol_path}: {err}'
					) from err

		umount(path)

	def create_btrfs_volumes(
		self,
		part_mod: PartitionModification,
		enc_conf: DiskEncryption | None = None,
	) -> None:
		info(f'Creating subvolumes: {part_mod.safe_dev_path}')

		# unlock the partition first if it's encrypted
		if enc_conf is not None and part_mod in enc_conf.partitions:
			if not part_mod.mapper_name:
				raise ValueError(
					'No device path specified for modification'
				)

			luks_handler = unlock_luks2_dev(
				part_mod.safe_dev_path,
				part_mod.mapper_name,
				enc_conf.encryption_password,
			)

			if not luks_handler.mapper_dev:
				raise DiskError('Failed to unlock luks device')

			dev_path = luks_handler.mapper_dev
		else:
			luks_handler = None
			dev_path = part_mod.safe_dev_path

		mount(
			dev_path,
			self._TMP_BTRFS_MOUNT,
			create_target_mountpoint=True,
			options=part_mod.mount_options,
		)

		for sub_vol in sorted(part_mod.btrfs_subvols, key=lambda x: x.name):
			debug(f'Creating subvolume: {sub_vol.name}')

			subvol_path = self._TMP_BTRFS_MOUNT / sub_vol.name

			SysCommand(
				['btrfs', 'subvolume', 'create', '-p', str(subvol_path)]
			)

		umount(dev_path)

		if luks_handler is not None and luks_handler.mapper_dev is not None:
			luks_handler.lock()

	def umount_all_existing(self, device_path: Path) -> None:
		if held := host_mounts(get_lsblk_info(device_path)):
			raise DiskError(
				f'{device_path} carries the running system '
				f'({", ".join(map(str, held))}), refusing to unmount it'
			)

		for node in stacked_mounts(get_lsblk_info(device_path)):
			debug(f'Unmounting stacked device: {node}')
			umount(node, recursive=True)

		debug(f'Unmounting all existing partitions: {device_path}')

		existing_partitions = self._devices[device_path].partition_infos

		for partition in existing_partitions:
			debug(f'Unmounting: {partition.path}')

			# un-mount for existing encrypted partitions
			if partition.fs_type == FilesystemType.CRYPTO_LUKS:
				Luks2(partition.path).lock()
			else:
				umount(partition.path, recursive=True)

	@staticmethod
	def _validate_addressable(
		modification: DeviceModification, partition_table: PartitionTable
	) -> None:
		# parted refuses these as "overlapping sectors", which reads like a
		# layout bug. using_gpt reads the on-disk label when nothing is wiped
		if modification.using_gpt(partition_table):
			return

		limit = PartitionTable.MBR.max_addressable(
			modification.device.device_info.sector_size
		)

		if limit is None:  # GPT only, for the type checker
			return

		mbr = PartitionTable.MBR.value
		for part_mod in modification.partitions:
			if limit < part_mod.start + part_mod.length:
				name = part_mod.mountpoint or part_mod.dev_path or ''
				raise DiskError(
					f'Partition {name} ends past what {mbr} can '
					f'address ({limit.format_highest()}); use GPT '
					'or shrink the layout'
				)

	def partition(
		self,
		modification: DeviceModification,
		partition_table: PartitionTable | None = None,
	) -> None:
		# Create a partition table on the block device and
		# create all partitions.
		partition_table = (
			partition_table
			or modification.partition_table
			or self.partition_table
		)

		self._validate_addressable(modification, partition_table)

		# WARNING: the entire device will be wiped and all data lost
		if modification.wipe:
			if (
				partition_table.is_mbr()
				and len(modification.partitions) > 3
			):
				raise DiskError(
					'Too many partitions on disk, MBR disks can '
					'only have 3 primary partitions'
				)

			self.wipe_dev(modification.device)
			disk = freshDisk(
				modification.device.disk.device, partition_table.value
			)
		else:
			info(f'Use existing device: {modification.device_path}')
			disk = modification.device.disk

		info(f'Creating partitions: {modification.device_path}')

		# don't touch existing partitions
		filtered_part = [p for p in modification.partitions if not p.exists()]

		for part_mod in filtered_part:
			# if the entire disk got nuked then we don't have to delete
			# any existing partitions anymore because
			# they're all gone already
			requires_delete = modification.wipe is False
			self._setup_partition(
				part_mod,
				modification.device,
				disk,
				requires_delete=requires_delete,
			)

		info(f'Committing partition table to {modification.device_path}')
		disk.commit()

		# Wait for kernel to process partition table changes
		self.udev_sync()

		# Deactivate any LVM VGs that may be holding the partitions
		self.lvm_deactivate_vgs_on_device(modification.device)

		# Sync after LVM deactivation before removing dm devices
		self.udev_sync()

		# Remove any remaining dm devices on this device
		for dm_name in self.dm_names_on_device(
			modification.device.device_info.path
		):
			debug(f'Force removing dm device: {dm_name}')
			try:
				SysCommand(f'dmsetup remove --force {dm_name}')
			except SysCallError:
				debug(f'dmsetup remove failed: {dm_name}')

		# Sync after dm cleanup
		self.udev_sync()

		# Wipe filesystem/LVM signatures from newly created partitions
		# to prevent "signature detected" errors
		for part_mod in filtered_part:
			# deleted ones point at a node that's gone after commit
			if (
				part_mod.status == ModificationStatus.DELETE
				or not part_mod.dev_path
			):
				continue
			self.wipefs(part_mod.dev_path)
			self.udev_sync()

	@staticmethod
	def _rebase(mountpoint: Path, base_mountpoint: Path) -> Path:
		return mountpoint.root / mountpoint.relative_to(base_mountpoint)

	def _pre_mounted_part(
		self, part_info: _PartitionInfo, base_mountpoint: Path
	) -> PartitionModification | None:
		mountpoint = next(
			(
				m
				for m in part_info.mountpoints
				if m.is_relative_to(base_mountpoint)
			),
			None,
		)

		if mountpoint is not None:
			part_mod = PartitionModification.from_existing_partition(
				part_info
			)
			if part_mod.mountpoint:
				part_mod.mountpoint = self._rebase(
					mountpoint, base_mountpoint
				)
			else:
				for subvol in part_mod.btrfs_subvols:
					if sm := subvol.mountpoint:
						subvol.mountpoint = self._rebase(
							sm, base_mountpoint
						)
			return part_mod

		if part_info.fs_type != FilesystemType.CRYPTO_LUKS:
			return None

		child = luks_child_mount(
			get_lsblk_info(part_info.path), base_mountpoint
		)
		if child is None:
			return None

		part_mod = PartitionModification.from_existing_partition(part_info)
		# uuid stays the container's: rd.luks.name= wants that one
		part_mod.luks_mapper = child.name
		if not self._fill_from_lsblk(part_mod, child, base_mountpoint):
			return None

		debug(
			f'Pre-mounted LUKS {part_info.path} via {child.path}: '
			f'{part_mod.fs_type} at {part_mod.mountpoint}'
		)
		return part_mod

	def _fill_from_lsblk(
		self,
		part_mod: PartitionModification,
		node: LsblkInfo,
		base_mountpoint: Path,
	) -> bool:
		# node is whatever carries the filesystem: the partition or device
		# itself, or the dm-crypt child when a LUKS container is in the way
		try:
			part_mod.fs_type = FilesystemType(_normalize_lsblk_fstype(node))
		except ValueError:
			debug(f'Unsupported filesystem on {node.path}: {node.fstype}')
			return False

		if part_mod.fs_type == FilesystemType.BTRFS:
			subvol_infos = self.get_btrfs_info(node.path, node)
			part_mod.btrfs_subvols = [
				SubvolumeModification.from_existing_subvol_info(i)
				for i in subvol_infos
			]
			for subvol in part_mod.btrfs_subvols:
				if sm := subvol.mountpoint:
					subvol.mountpoint = self._rebase(
						sm, base_mountpoint
					)
		else:
			mounted = next(
				m
				for m in node.mountpoints
				if m.is_relative_to(base_mountpoint)
			)
			part_mod.mountpoint = self._rebase(mounted, base_mountpoint)

		return True

	def _pre_mounted_whole_device(
		self, device: BDevice, base_mountpoint: Path
	) -> PartitionModification | None:
		dev_info = self._lsblk_info(device.device_info.path)

		if dev_info is None:
			return None

		node, mapper = dev_info, None

		if (
			_normalize_lsblk_fstype(dev_info)
			== FilesystemType.CRYPTO_LUKS.value
		):
			if (
				child := luks_child_mount(dev_info, base_mountpoint)
			) is None:
				return None
			node, mapper = child, child.name
		elif not any(
			m.is_relative_to(base_mountpoint) for m in dev_info.mountpoints
		):
			return None

		part_mod = PartitionModification(
			status=ModificationStatus.EXIST,
			type=PartitionType.PRIMARY,
			start=Size(0, Unit.sectors, device.device_info.sector_size),
			length=device.device_info.total_size,
			dev_path=device.device_info.path,
			# the container's when LUKS, which rd.luks.name= wants
			uuid=dev_info.uuid,
			luks_mapper=mapper,
			on_raid=bool(
				dev_info.type and dev_info.type.startswith('raid')
			),
		)

		if not self._fill_from_lsblk(part_mod, node, base_mountpoint):
			return None

		debug(
			f'Pre-mounted {dev_info.type} {dev_info.path}: '
			f'{part_mod.fs_type} at {part_mod.mountpoint}'
		)
		return part_mod

	def detect_pre_mounted_mods(
		self, base_mountpoint: Path
	) -> list[DeviceModification]:
		part_mods: dict[Path, list[PartitionModification]] = {}

		for device in self.devices:
			for part_info in device.partition_infos:
				part_mod = self._pre_mounted_part(
					part_info, base_mountpoint
				)
				if part_mod is None:
					continue
				path = Path(part_info.disk.device.path)
				part_mods.setdefault(path, []).append(part_mod)

			# an md array carries no partition table: the filesystem, or the
			# LUKS container holding it, sits on the device node itself
			if not device.partition_infos:
				whole = self._pre_mounted_whole_device(
					device, base_mountpoint
				)
				if whole is not None:
					part_mods.setdefault(
						device.device_info.path, []
					).append(whole)

		device_mods: list[DeviceModification] = []
		for device_path, mods in part_mods.items():
			device_mod = DeviceModification(
				self._devices[device_path], False, mods
			)
			device_mods.append(device_mod)

		return device_mods

	@staticmethod
	def dm_names_on_device(
		device_path: Path, sysfs: Path = Path('/sys/block')
	) -> list[str]:
		# `dmsetup ls` names every mapper on the host with no hint of what it
		# sits on; tearing all of them down took the host's own LUKS/LVM with
		# it. sysfs knows: /sys/block/dm-N/slaves/ lists the backing devices,
		# a partition of the disk or another dm-M for stacked mappers.
		disk = sysfs / device_path.name

		def hops_to_disk(block: str, hops: int) -> int | None:
			if block == disk.name or (disk / block).is_dir():
				return hops
			slaves = sysfs / block / 'slaves'
			if not block.startswith('dm-') or not slaves.is_dir():
				return None
			found = [
				hops_to_disk(s.name, hops + 1) for s in slaves.iterdir()
			]
			return max((h for h in found if h is not None), default=None)

		chained: list[tuple[int, str]] = []
		for dm in sysfs.glob('dm-*'):
			hops = hops_to_disk(dm.name, 0)
			if hops is not None:
				chained.append((hops, _dm_name(dm)))

		# deepest first: a mapper stacked on another must go before its base
		return [name for _, name in sorted(chained, reverse=True)]

	@staticmethod
	def wipefs(dev_path: Path) -> bool:
		# Wipe all filesystem/LVM/RAID signatures from a device.
		try:
			SysCommand(f'wipefs --all --force {dev_path}')
			return True
		except SysCallError:
			debug(f'wipefs failed on {dev_path}')
			return False

	def _wipe(self, dev_path: Path) -> None:
		# Wipe a device (partition or otherwise) of meta-data, be it file
		# system, LVM, etc. @param dev_path:      Device path of the partition
		# to be wiped. @type dev_path:               str
		with dev_path.open('wb') as p:
			# 1-sector partitions exist (ChromeOS KERN-C/ROOT-C),
			# past-end write = ENOSPC
			size = p.seek(0, os.SEEK_END)
			p.seek(0)
			debug(f'Zeroing first {min(1024, size)} bytes of {dev_path}')
			p.write(bytearray(min(1024, size)))

	def wipe_dev(self, block_device: BDevice) -> None:
		# Wipe the block device of meta-data, be it file system, LVM, etc.
		# This is not intended to be secure, but rather to ensure that
		# auto-discovery tools don't recognize anything here.
		info(f'Wiping partitions and metadata: {block_device.device_info.path}')

		# VGs first: pvs finds them by the PV label wipefs erases, and an
		# active LV left behind ends up under dmsetup --force
		self.lvm_deactivate_vgs_on_device(block_device)

		# Wipe filesystem signatures first to prevent auto-discovery tools from
		# recognizing stale FS types during teardown (e.g. btrfs mount attempts)
		for partition in block_device.partition_infos:
			self.wipefs(partition.path)

		for partition in block_device.partition_infos:
			luks = Luks2(partition.path)
			if luks.is_luks():
				luks.erase()

			self._wipe(partition.path)

		self._wipe(block_device.device_info.path)

	@staticmethod
	def udev_sync() -> None:
		try:
			# a chroot (the bootstrap root) reads as one to
			# udevadm, which skips settle
			env = {'SYSTEMD_IN_CHROOT': '0'}
			SysCommand('udevadm settle', environment_vars=env)
		except (SysCallError, RequirementError) as err:
			debug(f'Failed to synchronize with udev: {err}')

		# settle skips a udevd without varlink (eudev, Debian 13), but
		# every udevd keeps this file while events are queued
		deadline = time.monotonic() + 10
		while Path('/run/udev/queue').exists():
			if time.monotonic() >= deadline:
				debug('udev queue still busy after 10s')
				return
			time.sleep(0.05)
