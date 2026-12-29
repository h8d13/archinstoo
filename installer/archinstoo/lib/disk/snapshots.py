import textwrap
from typing import TYPE_CHECKING

from archinstoo.lib.chroot import chroot_prefix
from archinstoo.lib.command import SysCommand
from archinstoo.lib.disk.fstab import mounted_at
from archinstoo.lib.disk.utils import is_mounted
from archinstoo.lib.exceptions import DiskError, SysCallError
from archinstoo.lib.models.bootloader import Bootloader
from archinstoo.lib.models.device import GRUB_SNAPSHOT_PACKAGES, SnapshotType
from archinstoo.lib.output import debug, info

if TYPE_CHECKING:
	from archinstoo.lib.installer import Installer

_BOOT_HOOK = '50-archinstoo-boot'

# the ESP is in no snapshot: going back across a kernel update leaves its
# kernel/UKI newer than the restored modules, so rebuild from that root
_BOOT_HOOK_SCRIPT = textwrap.dedent(
	"""\
	#!/bin/sh
	if [ -n "$TS_SNAPSHOT_PATH" ]; then
		# timeshift: run on the old system, the top level mounted above it
		root="${TS_SNAPSHOT_PATH%/timeshift-btrfs/*}/@"
	else
		# snapper: `rollback` skips the set-default-snapshot hooks
		case "$1" in
			rollback-post) num=$5 ;;
			set-default-snapshot-post) num=$4 ;;
			*) exit 0 ;;
		esac
		[ "$2" = / ] && [ "$3" = btrfs ] || exit 0
		root="/.snapshots/$num/snapshot"
	fi
	[ -d "$root/usr/lib/modules" ] || exit 0

	mounted=''
	cleanup() {
		for m in $mounted; do umount "$m"; done
	}
	trap cleanup EXIT

	# every place an ESP or XBOOTLDR can be mounted, /boot before /boot/efi;
	# a plain directory is the root's own and stays unbound
	for dir in /dev /proc /sys /run /efi /boot /boot/efi; do
		mountpoint -q "$dir" || continue
		mount --bind "$dir" "$root$dir" || exit 1
		mounted="$root$dir $mounted"
	done

	# pacman's own kernel step: the root's presets pick UKI or FAT /boot
	for kver in "$root"/usr/lib/modules/*/vmlinuz; do
		printf '%s\\n' "${kver#"$root"/}"
	done | chroot "$root" /usr/share/libalpm/scripts/mkinitcpio install
	"""
)


class SnapshotInstaller:
	# One per setup_btrfs_snapshot() call, before the bootloader and genfstab:
	# grub-mkconfig and findmnt pick up what it leaves
	def __init__(
		self,
		installation: Installer,
		snapshot_type: SnapshotType,
		bootloader: Bootloader | None,
		rollback: bool,
	) -> None:
		self.target = installation.target
		self._installation = installation
		self._type = snapshot_type
		self._bootloader = bootloader
		self._rollback = rollback

	def install(self) -> None:
		match self._type:
			case SnapshotType.Snapper:
				self._setup_snapper()
			case SnapshotType.Timeshift:
				self._setup_timeshift()

		if self._bootloader == Bootloader.Grub:
			debug('Setting up grub integration for either')
			self._installation.pacman.strap(GRUB_SNAPSHOT_PACKAGES)
			self._configure_grub_btrfsd()
			self._installation.enable_service('grub-btrfsd')

	def _setup_snapper(self) -> None:
		debug('Setting up Btrfs snapper')
		self._installation.pacman.strap(self._type.packages)

		snapper: dict[str, str] = {
			'root': '/',
			'home': '/home',
		}

		for config_name, mountpoint in snapper.items():
			# snapper create-config makes its own .snapshots subvolume and
			# errors if one exists (e.g. a manual layout that pre-created
			# it); skip rather than abort the whole install
			if (
				self.target / mountpoint.lstrip('/') / '.snapshots'
			).exists():
				info(
					'snapper: .snapshots already present at '
					f'{mountpoint}, skipping create-config'
				)
				continue

			command = [
				*chroot_prefix(self.target),
				'snapper',
				'--no-dbus',
				'-c',
				config_name,
				'create-config',
				mountpoint,
			]

			try:
				SysCommand(command, peek_output=True)
			except SysCallError as err:
				raise DiskError(
					f'Could not setup Btrfs snapper: {err}'
				) from err

		self._installation.enable_service('snapper-timeline.timer')
		self._installation.enable_service('snapper-cleanup.timer')

		if self._rollback:
			self._setup_snapper_rollback()

	def _setup_timeshift(self) -> None:
		debug('Setting up Btrfs timeshift')

		self._installation.pacman.strap(self._type.packages)
		self._installation.enable_service('cronie')
		# timeshift restores by swapping @ and keeps it pinned, so only the
		# boot files need to follow, whichever loader reads them
		self._write_boot_hook('etc/timeshift/restore-hooks.d')

	def _setup_snapper_rollback(self) -> None:
		debug('Setting up snapper rollback')

		# the default subvolume is what boots once nothing pins the root
		SysCommand(['btrfs', 'subvolume', 'set-default', str(self.target)])

		# create-config nests .snapshots inside the root subvolume, and a
		# snapshot leaves nested subvolumes out: booted into one, /.snapshots
		# is empty.
		# Mounted before genfstab, as @swap is, so its entry comes from findmnt.
		# A layout's own (@snapshots at /.snapshots) is mounted there already,
		# and create-config skipped: there is no nested one to mount
		snapshots = self.target / '.snapshots'
		if not is_mounted(snapshots):
			root = mounted_at(self.target)
			SysCommand(
				[
					'mount',
					'-o',
					f'subvol={root["fsroot"]}/.snapshots',
					f'UUID={root["uuid"]}',
					str(snapshots),
				]
			)

		self._write_boot_hook('usr/lib/snapper/plugins')

	def _write_boot_hook(self, directory: str) -> None:
		hook = self.target / directory / _BOOT_HOOK
		hook.parent.mkdir(parents=True, exist_ok=True)
		hook.write_text(_BOOT_HOOK_SCRIPT)
		hook.chmod(0o755)

	def _configure_grub_btrfsd(self) -> None:
		snapshot_path = (
			'--timeshift-auto'
			if self._type == SnapshotType.Timeshift
			else '/.snapshots'
		)

		debug(
			f'Configuring grub-btrfsd service for {self._type} '
			f'at {snapshot_path}'
		)

		# Works for either snapper or ts just adapting default paths above
		# https://www.freedesktop.org/software/systemd/man/latest/systemd.unit.html#id-1.14.3
		systemd_dir = self.target / 'etc/systemd/system/grub-btrfsd.service.d'
		systemd_dir.mkdir(parents=True, exist_ok=True)

		override_conf = systemd_dir / 'override.conf'

		config_content = textwrap.dedent(
			"""
			[Service]
			ExecStart=
			ExecStart=/usr/bin/grub-btrfsd --syslog {snapshot_path}
			"""
		).format(snapshot_path=snapshot_path)

		override_conf.write_text(config_content)
		override_conf.chmod(0o644)
