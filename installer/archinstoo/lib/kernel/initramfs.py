import re
from typing import TYPE_CHECKING

from archinstoo.lib.exceptions import SysCallError
from archinstoo.lib.hardware import SysInfo
from archinstoo.lib.models.device import EncryptionType
from archinstoo.lib.models.packages import LVM
from archinstoo.lib.output import debug, info, log, warn

if TYPE_CHECKING:
	from pathlib import Path

	from archinstoo.lib.installer import Installer
	from archinstoo.lib.models.device import DiskLayoutConfiguration

RAID_HOOK = 'mdadm_udev'  # the package is mdadm


class Initramfs:
	# what the install puts into mkinitcpio.conf before building the image.
	# The add_*/drop_* methods reorder the lists as the layout demands
	# (sd-encrypt, lvm2, mdadm_udev); keyfiles append to files directly.
	# build() writes them and runs mkinitcpio
	def __init__(self) -> None:
		self.modules: list[str] = []
		self.binaries: list[str] = []
		self.files: list[str] = []
		# systemd flavour of the stock hook order
		self.hooks: list[str] = [
			'base',
			'systemd',
			'autodetect',
			'microcode',
			'modconf',
			'kms',
			'keyboard',
			'sd-vconsole',
			'block',
			'filesystems',
			'fsck',
		]
		# the hook only knows x86 vendors and warns its way out elsewhere
		if not SysInfo.is_x86_64():
			self.hooks.remove('microcode')

	def add_layout(self, disk_config: DiskLayoutConfiguration) -> None:
		enc = disk_config.disk_encryption

		if disk_config.lvm_config:
			self.add_lvm()
			types = {EncryptionType.LVM_ON_LUKS, EncryptionType.LUKS_ON_LVM}
			if enc and enc.encryption_type in types:
				self.add_encrypt(before=LVM)
			return

		if disk_config.on_raid():
			self.add_raid()
		if enc and any(p in enc.partitions for p in disk_config.filesystems()):
			self.add_encrypt()

	def add_lvm(self) -> None:
		# after block so the volume group's device is online before lvm2
		# activates it; add_encrypt(before=LVM) then slots sd-encrypt in
		# between, the order the wiki gives for LVM on LUKS
		debug(f'Inserting {LVM} hook before filesystems')
		self.hooks.insert(self.hooks.index('filesystems'), LVM)

	def add_raid(self) -> None:
		# after block so the member devices are online, before sd-encrypt and
		# filesystems: both need /dev/mdN to already exist
		if RAID_HOOK not in self.hooks:
			debug(f'Inserting {RAID_HOOK} hook after block')
			self.hooks.insert(self.hooks.index('block') + 1, RAID_HOOK)

	def add_encrypt(self, before: str = 'filesystems') -> None:
		if 'sd-encrypt' not in self.hooks:
			debug(f'Inserting sd-encrypt hook before {before}')
			self.hooks.insert(self.hooks.index(before), 'sd-encrypt')

	def write_conf(self, target: Path) -> None:
		with (target / 'etc/mkinitcpio.conf').open('r+') as mkinit:
			content = mkinit.read()
			content = re.sub(
				r'\nMODULES=(.*)',
				f'\nMODULES=({" ".join(self.modules)})',
				content,
			)
			content = re.sub(
				r'\nBINARIES=(.*)',
				f'\nBINARIES=({" ".join(self.binaries)})',
				content,
			)
			content = re.sub(
				r'\nFILES=(.*)',
				f'\nFILES=({" ".join(self.files)})',
				content,
			)
			content = re.sub(
				r'\nHOOKS=(.*)',
				f'\nHOOKS=({" ".join(self.hooks)})',
				content,
			)
			mkinit.seek(0)
			mkinit.truncate()
			mkinit.write(content)

		debug(
			f'mkinitcpio.conf HOOKS=({" ".join(self.hooks)}) '
			f'MODULES=({" ".join(self.modules)}) '
			f'FILES=({" ".join(self.files)})'
		)

	def build(self, installation: Installer, flags: list[str]) -> bool:
		self.write_conf(installation.target)
		info('Building initramfs...', step=True)

		try:
			installation.arch_chroot(
				f'mkinitcpio {" ".join(flags)}', peek_output=True
			)
			return True
		except SysCallError as e:
			warn(f'mkinitcpio failed: {e}')
			if e.worker_log:
				log(e.worker_log.decode())
			return False
