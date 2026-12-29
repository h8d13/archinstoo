import os
import re
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from archinstoo.lib.command import SysCommand
from archinstoo.lib.disk.fstab import mounted_at
from archinstoo.lib.exceptions import DiskError
from archinstoo.lib.hardware import SysInfo
from archinstoo.lib.models.device import FilesystemType
from archinstoo.lib.output import info

if TYPE_CHECKING:
	from pathlib import Path

	from archinstoo.lib.installer import Installer


# @swap sits beside @, not inside it: a root restore (snapper rollback,
# Timeshift) swaps @ out by name and a nested subvolume stays behind with
# the old one, leaving /swap empty. Mounted before genfstab, so the fstab
# entry comes from findmnt like every other subvolume
def _mount_swap_subvol(target: Path, fs_uuid: str) -> None:
	dev = f'UUID={fs_uuid}'
	with TemporaryDirectory() as top:
		SysCommand(['mount', '-o', 'subvolid=5', dev, top])
		try:
			SysCommand(['btrfs', 'subvolume', 'create', f'{top}/@swap'])
		finally:
			SysCommand(['umount', top])

	swap_dir = target / 'swap'
	swap_dir.mkdir(exist_ok=True)
	SysCommand(['mount', '-o', 'subvol=@swap', dev, str(swap_dir)])


def _resume_offset(installation: Installer, fs_type: str, swapfile: str) -> str:
	if fs_type == FilesystemType.BTRFS:
		result = installation.arch_chroot(
			[
				'btrfs',
				'inspect-internal',
				'map-swapfile',
				'-r',
				swapfile,
			]
		)
		return (
			result.stdout.decode().strip()
			if isinstance(result, CompletedProcess)
			else str(result).strip()
		)

	# the kernel wants the offset in PAGE_SIZE units, filefrag's
	# default unit is the fs block size; page size is an arch
	# property (arm64 kernels ship 4k/16k/64k), not always 4096
	page_size = os.sysconf('SC_PAGE_SIZE')
	result = installation.arch_chroot(
		['filefrag', f'-b{page_size}', '-v', swapfile]
	)
	out = (
		result.stdout.decode()
		if isinstance(result, CompletedProcess)
		else str(result)
	)
	match = re.search(r'^\s*0:\s+\d+\.\.\s*\d+:\s+(\d+)', out, re.MULTILINE)
	if not match:
		raise DiskError(
			f'Could not determine swap file offset from filefrag:\n{out}'
		)
	return match.group(1)


# No resume hook (the systemd initramfs hook ships it) and no kernel
# params on UEFI (systemd-sleep records the HibernateLocation EFI var);
# only BIOS needs resume=/resume_offset=.
def setup_swapfile(installation: Installer, size_gib: int) -> tuple[str, list[str]]:
	# ceil MemTotal (kB) to GiB: the image must fit even on a full RAM
	size = size_gib or -(-SysInfo.mem_total() // 2**20)
	root_fs = mounted_at(installation.target)
	fs_type = root_fs['fstype']
	info(f'Setting up {size}GiB swap file on {fs_type}')

	if fs_type == FilesystemType.BTRFS:
		swapfile = '/swap/swapfile'
		_mount_swap_subvol(installation.target, root_fs['uuid'])
		installation.arch_chroot(
			[
				'btrfs',
				'filesystem',
				'mkswapfile',
				'--size',
				f'{size}g',
				'--uuid',
				'clear',
				swapfile,
			]
		)
	else:
		swapfile = '/swapfile'
		# run from host: mkswap refuses any path listed in /proc/swaps,
		# and the chroot shares the host /proc (H2T host with /swapfile)
		SysCommand(
			[
				'mkswap',
				'-U',
				'clear',
				'--size',
				f'{size}G',
				'--file',
				str(installation.target / swapfile.lstrip('/')),
			]
		)

	fstab_entry = f'{swapfile}\tnone\tswap\tdefaults\t0\t0'
	kernel_params: list[str] = []

	if not SysInfo.has_uefi():
		fs_uuid = root_fs['uuid']
		offset = _resume_offset(installation, fs_type, swapfile)
		kernel_params = [f'resume=UUID={fs_uuid}', f'resume_offset={offset}']
	return fstab_entry, kernel_params
