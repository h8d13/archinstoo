import math
import time
from typing import TYPE_CHECKING

from archinstoo.lib.models.device import (
	BOOT_ITER_TIME,
	BOOT_PBKDF_MEMORY,
	DeviceModification,
	DiskEncryption,
	DiskLayoutConfiguration,
	DiskLayoutType,
	EncryptionType,
	FilesystemType,
	LvmConfiguration,
	LvmVolume,
	LvmVolumeGroup,
	ModificationStatus,
	PartitionModification,
	SectorSize,
	Size,
	Unit,
)
from archinstoo.lib.output import debug, info, warn
from archinstoo.lib.tui.curses_menu import Tui
from archinstoo.lib.tui.prompts import confirm_abort

from .cleanup import teardown_layout
from .device_handler import DeviceHandler
from .lvm import lvm_group_info, lvm_vol_info

if TYPE_CHECKING:
	from pathlib import Path

	from .luks import Luks2


_CHANGE_LABEL = {
	ModificationStatus.CREATE: 'create',
	ModificationStatus.MODIFY: 'format',
	ModificationStatus.DELETE: 'delete',
}


# the VG is smaller than the PVs (metadata), so volumes sized off the PVs ask
# for more than it holds: the largest volume gives that back. Size.__sub__ is
# abs(), so the direction is checked here, a VG with room to spare needs none.
# Rounded up to a 4 MiB physical extent so lvcreate's own rounding does not
# eat into space the next volume needs
def lvm_overcommit_offset(desired: Size, avail: Size) -> Size | None:
	if not avail < desired:
		return None
	pe_bytes = Size(4, Unit.MiB, SectorSize.default()).convert(Unit.B).value
	pe_count = math.ceil((desired - avail).convert(Unit.B).value / pe_bytes)
	return Size(pe_count * pe_bytes, Unit.B, SectorSize.default())


def pending_changes(device_mods: list[DeviceModification]) -> list[str]:
	# "Starting device modifications" read as a whole-disk wipe to
	# people keeping Windows
	# on the same SSD; spell out what is touched https://github.com/archlinux/archinstall/issues/2334
	lines = ['Pending disk changes:']
	for mod in device_mods:
		if mod.wipe:
			lines.append(
				f'  wipe    {mod.device_path} (every partition on it)'
			)
			continue
		for part in mod.partitions:
			if part.status == ModificationStatus.EXIST:
				continue
			target = (
				part.dev_path
				or f'{mod.device_path} +{part.length.format_highest()}'
			)
			fs = part.fs_type.value if part.fs_type else ''
			lines.append(
				f'  {_CHANGE_LABEL[part.status]:<8}{target} '
				f'{fs} {part.mountpoint or ""}'.rstrip()
			)
	return lines


class FilesystemHandler:
	def __init__(
		self,
		disk_config: DiskLayoutConfiguration,
		device_handler: DeviceHandler | None = None,
	) -> None:
		self._disk_config = disk_config
		self._enc_config = disk_config.disk_encryption
		self._device_handler = device_handler or DeviceHandler()

	def perform_filesystem_operations(self, show_countdown: bool = True) -> None:
		if self._disk_config.config_type == DiskLayoutType.Pre_mount:
			debug(
				'Disk layout configuration is set to '
				'pre-mount, not performing any operations'
			)
			return

		device_mods = [
			d
			for d in self._disk_config.device_modifications
			if d.partitions
		]

		if not device_mods:
			debug('No modifications required')
			return

		# skip devices that aren't being wiped and have no
		# new/modified partitions
		active_mods = [
			d
			for d in device_mods
			if d.wipe or any(p.is_create_or_modify() for p in d.partitions)
		]

		if not active_mods:
			debug(
				'No disk operations required (all partitions '
				'are existing)'
			)
			return

		if lvm_config := self._disk_config.lvm_config:
			self._device_handler.lvm_check_vg_names(
				(vg.name for vg in lvm_config.vol_groups),
				(mod.device_path for mod in active_mods),
			)

		if self._enc_config:
			self._device_handler.luks_check_mapper_names(
				(
					name
					for part in self._enc_config.partitions
					if (name := part.mapper_name)
				),
				(mod.device_path for mod in active_mods),
			)

		if show_countdown:
			self._final_warning(active_mods)

		try:
			self._apply_modifications(active_mods, device_mods)
		except BaseException:
			# open LUKS and active VGs would hold the disk on a retry
			self._teardown()
			raise

	def _teardown(self) -> None:
		enc = self._enc_config or DiskEncryption(EncryptionType.NO_ENCRYPTION)
		handler = self._device_handler
		try:
			teardown_layout(None, self._disk_config, enc, handler)
		except Exception as err:
			warn(f'Failed to tear down after disk error: {err}')

	def _apply_modifications(
		self,
		active_mods: list[DeviceModification],
		device_mods: list[DeviceModification],
	) -> None:
		# Setup the blockdevice, filesystem (and optionally encryption).
		# Once that's done, we'll hand over to perform_installation()

		# make sure all devices are unmounted
		for mod in active_mods:
			self._device_handler.umount_all_existing(mod.device_path)

		for mod in active_mods:
			self._device_handler.partition(mod)

		self._device_handler.udev_sync()

		if self._disk_config.lvm_config:
			for mod in device_mods:
				boot_part = (
					mod.get_boot_partition()
					or mod.get_efi_partition()
				)
				if boot_part:
					debug(
						'Formatting boot partition: '
						f'{boot_part.dev_path}'
					)
					self._format_partitions([boot_part])

			self.perform_lvm_operations()
		else:
			for mod in device_mods:
				self._format_partitions(mod.partitions)

				for part_mod in mod.partitions:
					if (
						part_mod.fs_type == FilesystemType.BTRFS
						and part_mod.is_create_or_modify()
					):
						self._device_handler.create_btrfs_volumes(
							part_mod,
							enc_conf=self._enc_config,
						)

	def _format_partitions(
		self,
		partitions: list[PartitionModification],
	) -> None:
		# Format can be given an overriding path, for instance /dev/null to test
		# the formatting functionality and in essence the support for the given
		# filesystem. don't touch existing partitions or raw partitions (e.g.
		# BIOS boot ef02), or LVM PVs (pvcreate handles those)
		create_or_modify_parts = [
			p
			for p in partitions
			if p.is_create_or_modify()
			and p.fs_type is not None
			and p.fs_type is not FilesystemType.LVM
		]

		self._validate_partitions(create_or_modify_parts)

		for part_mod in create_or_modify_parts:
			# partition will be encrypted
			if (
				self._enc_config is not None
				and part_mod in self._enc_config.partitions
			):
				# GRUB has limited memory for argon2 decryption;
				# use reduced pbkdf memory and iter time so
				# GRUB can decrypt /boot
				is_boot = part_mod.is_boot()
				uses_argon2 = self._enc_config.pbkdf.is_argon2
				pbkdf_memory = (
					BOOT_PBKDF_MEMORY
					if is_boot and uses_argon2
					else None
				)
				iter_time = BOOT_ITER_TIME if is_boot else None

				self._device_handler.format_encrypted(
					part_mod.safe_dev_path,
					part_mod.mapper_name,
					part_mod.safe_fs_type,
					self._enc_config,
					pbkdf_memory=pbkdf_memory,
					iter_time=iter_time,
				)
			else:
				self._device_handler.format(
					part_mod.safe_fs_type, part_mod.safe_dev_path
				)

			# synchronize with udev before using lsblk
			self._device_handler.udev_sync()

			lsblk_info = self._device_handler.fetch_part_info(
				part_mod.safe_dev_path
			)

			part_mod.partn = lsblk_info.partn
			part_mod.partuuid = lsblk_info.partuuid
			part_mod.uuid = lsblk_info.uuid

	def _validate_partitions(self, partitions: list[PartitionModification]) -> None:
		checks = {
			# verify that all partitions have a path set (which implies that
			# they have been created)
			lambda x: x.dev_path is None: ValueError(
				'When formatting, all partitions must have a path set'
			),
			# crypto luks is not a valid file system type
			lambda x: x.fs_type is FilesystemType.CRYPTO_LUKS: ValueError(
				'Crypto luks cannot be set as a filesystem type'
			),
			# file system type must be set
			lambda x: x.fs_type is None: ValueError(
				'File system type must be set for modification'
			),
		}

		for check, exc in checks.items():
			if next(filter(check, partitions), None) is not None:
				raise exc

	def perform_lvm_operations(self) -> None:
		info('Setting up LVM config...')

		if not self._disk_config.lvm_config:
			return

		if (
			self._enc_config
			and self._enc_config.encryption_type
			!= EncryptionType.NO_ENCRYPTION
		):
			self._setup_lvm_encrypted(
				self._disk_config.lvm_config,
				self._enc_config,
			)
		else:
			self._setup_lvm(self._disk_config.lvm_config)
			self._format_lvm_vols(self._disk_config.lvm_config)

	def _setup_lvm_encrypted(
		self, lvm_config: LvmConfiguration, enc_config: DiskEncryption
	) -> None:
		if enc_config.encryption_type == EncryptionType.LVM_ON_LUKS:
			enc_mods = self._encrypt_partitions(
				enc_config, lock_after_create=False
			)

			self._setup_lvm(lvm_config, enc_mods)
			self._format_lvm_vols(lvm_config)

			# Don't close LVM or LUKS during setup - keep everything active
			# The installation phase will handle unlocking and mounting
			# Closing causes "parent leaked" and lvchange errors
		elif enc_config.encryption_type == EncryptionType.LUKS_ON_LVM:
			self._setup_lvm(lvm_config)
			enc_vols = self._encrypt_lvm_vols(lvm_config, enc_config, False)
			self._format_lvm_vols(lvm_config, enc_vols)

			# Lock LUKS devices but keep LVM active
			# LVM volumes must remain active for later
			# re-unlock during installation
			for luks in enc_vols.values():
				luks.lock()

	def _setup_lvm(
		self,
		lvm_config: LvmConfiguration,
		enc_mods: dict[PartitionModification, Luks2] | None = None,
	) -> None:
		if enc_mods is None:
			enc_mods = {}

		self._lvm_create_pvs(lvm_config, enc_mods)

		for vg in lvm_config.vol_groups:
			pv_dev_paths = self._get_all_pv_dev_paths(vg.pvs, enc_mods)

			self._device_handler.lvm_vg_create(pv_dev_paths, vg.name)

			# figure out what the actual available size in the group is
			vg_info = lvm_group_info(vg.name)

			if not vg_info:
				raise ValueError('Unable to fetch VG info')

			desired_size = sum(
				(vol.length for vol in vg.volumes),
				Size(0, Unit.B, SectorSize.default()),
			)
			max_vol_offset = lvm_overcommit_offset(
				desired_size, vg_info.vg_size
			)
			max_vol = max(vg.volumes, key=lambda x: x.length)

			for lv in vg.volumes:
				offset = max_vol_offset if lv == max_vol else None

				debug(
					f'vg: {vg.name}, vol: {lv.name}, '
					f'offset: {offset}'
				)
				self._device_handler.lvm_vol_create(vg.name, lv, offset)

				attempt = 0
				while True:
					attempt += 1
					debug(
						f'Waiting for LVM volume {lv.name} '
						f'(attempt {attempt})'
					)
					if lvm_vol_info(vg.name, lv.name) is not None:
						break

					time.sleep(1)

			self._lvm_vol_handle_e2scrub(vg)

	def _format_lvm_vols(
		self,
		lvm_config: LvmConfiguration,
		enc_vols: dict[LvmVolume, Luks2] | None = None,
	) -> None:
		if enc_vols is None:
			enc_vols = {}

		for vol in lvm_config.get_all_volumes():
			if enc_vol := enc_vols.get(vol):
				if not enc_vol.mapper_dev:
					raise ValueError('No mapper device defined')
				path = enc_vol.mapper_dev
			else:
				path = vol.safe_dev_path

			# wait a bit otherwise the mkfs will fail as it can't
			# find the mapper device yet
			self._device_handler.format(vol.fs_type, path)

			if vol.fs_type == FilesystemType.BTRFS:
				self._device_handler.create_lvm_btrfs_subvolumes(
					path, vol.btrfs_subvols, vol.mount_options
				)

	def _lvm_create_pvs(
		self,
		lvm_config: LvmConfiguration,
		enc_mods: dict[PartitionModification, Luks2] | None = None,
	) -> None:
		if enc_mods is None:
			enc_mods = {}

		pv_paths: set[Path] = set()

		for vg in lvm_config.vol_groups:
			pv_paths |= self._get_all_pv_dev_paths(vg.pvs, enc_mods)

		self._device_handler.lvm_pv_create(pv_paths)

	def _get_all_pv_dev_paths(
		self,
		pvs: list[PartitionModification],
		enc_mods: dict[PartitionModification, Luks2] | None = None,
	) -> set[Path]:
		if enc_mods is None:
			enc_mods = {}

		pv_paths: set[Path] = set()

		for pv in pvs:
			if enc_pv := enc_mods.get(pv):
				if mapper := enc_pv.mapper_dev:
					pv_paths.add(mapper)
			else:
				pv_paths.add(pv.safe_dev_path)

		return pv_paths

	def _encrypt_lvm_vols(
		self,
		lvm_config: LvmConfiguration,
		enc_config: DiskEncryption,
		lock_after_create: bool = True,
	) -> dict[LvmVolume, Luks2]:
		enc_vols: dict[LvmVolume, Luks2] = {}

		for vol in lvm_config.get_all_volumes():
			if vol in enc_config.lvm_volumes:
				luks_handler = self._device_handler.encrypt(
					vol.safe_dev_path,
					vol.mapper_name,
					enc_config.encryption_password,
					lock_after_create,
					iter_time=enc_config.iter_time,
					pbkdf=enc_config.pbkdf,
					cipher=enc_config.cipher,
				)

				enc_vols[vol] = luks_handler

		return enc_vols

	def _encrypt_partitions(
		self,
		enc_config: DiskEncryption,
		lock_after_create: bool = True,
	) -> dict[PartitionModification, Luks2]:
		enc_mods: dict[PartitionModification, Luks2] = {}

		for mod in self._disk_config.device_modifications:
			# deleted ones are gone and keep their old fs_type (crypto_LUKS)
			filtered_part = [
				p for p in mod.partitions if p.is_create_or_modify()
			]

			self._validate_partitions(filtered_part)

			for part_mod in filtered_part:
				if part_mod in enc_config.partitions:
					# GRUB has limited memory for argon2 decryption;
					# use reduced pbkdf memory and iter time for
					# /boot so GRUB can decrypt it
					is_boot = part_mod.is_boot()
					uses_argon2 = enc_config.pbkdf.is_argon2
					pbkdf_memory = (
						BOOT_PBKDF_MEMORY
						if is_boot and uses_argon2
						else None
					)
					iter_time = (
						BOOT_ITER_TIME
						if is_boot
						else enc_config.iter_time
					)

					luks_handler = self._device_handler.encrypt(
						part_mod.safe_dev_path,
						part_mod.mapper_name,
						enc_config.encryption_password,
						lock_after_create=lock_after_create,
						iter_time=iter_time,
						pbkdf_memory=pbkdf_memory,
						pbkdf=enc_config.pbkdf,
						cipher=enc_config.cipher,
					)

					enc_mods[part_mod] = luks_handler

		return enc_mods

	def _lvm_vol_handle_e2scrub(self, vol_gp: LvmVolumeGroup) -> None:
		# from arch wiki:
		# If a logical volume will be formatted with ext4, leave at least 256
		# MiB free space in the volume group to allow using e2scrub
		if any(vol.fs_type == FilesystemType.EXT4 for vol in vol_gp.volumes):
			largest_vol = max(vol_gp.volumes, key=lambda x: x.length)

			self._device_handler.lvm_vol_reduce(
				largest_vol.safe_dev_path,
				Size(256, Unit.MiB, SectorSize.default()),
			)

	def _final_warning(self, device_mods: list[DeviceModification]) -> bool:
		# Issue a final warning before we continue with something un-revertable.
		# We count down from 5 to 0.
		Tui.print('\n'.join(pending_changes(device_mods)) + '\n', row=0)
		out = 'Starting device modifications in '
		Tui.print(out, row=0, endl='')

		try:
			countdown = '\n5...4...3...2...1\n'
			for c in countdown:
				Tui.print(c, row=0, endl='')
				time.sleep(0.25)
		except KeyboardInterrupt:
			with Tui():
				confirm_abort()

		return True
