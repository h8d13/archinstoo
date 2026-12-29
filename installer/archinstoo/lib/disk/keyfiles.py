import os
from typing import TYPE_CHECKING

from archinstoo.lib.disk.luks import KEYFILE_DIR, Luks2
from archinstoo.lib.models.device import (
	DiskEncryption,
	EncryptionType,
)
from archinstoo.lib.output import debug, info

if TYPE_CHECKING:
	from collections.abc import Sequence
	from pathlib import Path

	from archinstoo.lib.models.device import LvmVolume, PartitionModification


class KeyFileGenerator:
	# keyfiles and crypttab entries for the non-root LUKS devices, plus the
	# root auto-unlock slot sd-encrypt picks up from /etc/cryptsetup-keys.d
	def __init__(self, target: Path, disk_encryption: DiskEncryption) -> None:
		self.target = target
		self._disk_encryption = disk_encryption
		self._files: list[str] = []

	def generate(self) -> list[str]:
		# returns the in-target keyfile paths mkinitcpio FILES must embed
		enc_type = self._disk_encryption.encryption_type
		if enc_type is EncryptionType.NO_ENCRYPTION:
			return []

		info(f'Generating key files for {enc_type.value}...')
		match enc_type:
			case EncryptionType.LUKS:
				self._generate_entries(self._disk_encryption.partitions)
			case EncryptionType.LUKS_ON_LVM:
				self._generate_entries(
					self._disk_encryption.lvm_volumes
				)
			case EncryptionType.LVM_ON_LUKS:
				# LvmOnLuks: the LUKS container holds an LVM PV, root is
				# a volume inside it. The partition itself isn't "root",
				# so _generate_entries can't detect it via
				# is_root(). Handle it directly here.
				if self._disk_encryption.auto_unlock_root:
					for (
						part_mod
					) in self._disk_encryption.partitions:
						if (
							part_mod.is_boot()
							or part_mod.is_efi()
						):
							continue
						luks_handler = Luks2(
							part_mod.safe_dev_path,
							mapper_name=part_mod.mapper_name,
							password=self._disk_encryption.encryption_password,
						)
						self._create_root_keyfile(
							luks_handler,
							mapper_name='cryptlvm',
						)
						break
		return self._files

	def _generate_entries(
		self, devs: Sequence[PartitionModification | LvmVolume]
	) -> None:
		enc = self._disk_encryption
		# on an unencrypted root a keyfile would sit in plaintext, and a
		# pre-opened device has no passphrase to add one: both prompt at boot
		use_keyfile = (
			any(d.is_root() for d in devs) and not enc.is_pre_mounted()
		)

		for dev in devs:
			luks_handler = Luks2(
				dev.safe_dev_path,
				mapper_name=dev.mapper_name,
				password=enc.encryption_password,
			)

			if dev.is_root():
				if enc.auto_unlock_root:
					self._create_root_keyfile(luks_handler)
				continue

			debug(f'Creating crypttab entry: {dev.dev_path}')
			if use_keyfile:
				pbkdf_memory, iter_time = enc.slot_limits(dev)
				luks_handler.create_keyfile(
					self.target,
					pbkdf_memory=pbkdf_memory,
					iter_time=iter_time,
					pbkdf=enc.pbkdf,
				)
			else:
				luks_handler.create_crypttab_entry(self.target)

	def _create_root_keyfile(
		self, luks_handler: Luks2, mapper_name: str = 'root'
	) -> None:
		# sd-encrypt standard path and add it as a LUKS
		# key slot so the volume can be auto-unlocked from the initramfs.
		# sd-encrypt auto-detects keys at /etc/cryptsetup-keys.d/<name>.key.
		kf_path = KEYFILE_DIR / f'{mapper_name}.key'
		keyfile = self.target / kf_path.relative_to('/')

		debug(f'Creating key-file: {keyfile}')
		keyfile.parent.mkdir(parents=True, exist_ok=True)
		keyfile.write_bytes(os.urandom(2048))
		keyfile.chmod(0o000)

		# initramfs unlocks this slot on the host CPU, user's iter_time applies
		luks_handler.add_key(
			keyfile,
			iter_time=self._disk_encryption.iter_time,
			pbkdf=self._disk_encryption.pbkdf,
		)

		if str(kf_path) not in self._files:
			self._files.append(str(kf_path))
