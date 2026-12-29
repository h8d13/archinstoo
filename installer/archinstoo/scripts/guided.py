import subprocess
import time
from functools import partial
from typing import TYPE_CHECKING

from archinstoo.lib.applications.application_handler import install_applications
from archinstoo.lib.args import ArchConfig, get_arch_config_handler
from archinstoo.lib.authentication.shell import install_shells
from archinstoo.lib.bootloader.validation import validate_bootloader
from archinstoo.lib.chroot import drop_to_shell, run_custom_user_commands
from archinstoo.lib.configuration import require_disk_config, resolve_config
from archinstoo.lib.disk.device_handler import DeviceHandler
from archinstoo.lib.disk.filesystem import FilesystemHandler
from archinstoo.lib.disk.lsblk import disk_layouts
from archinstoo.lib.global_menu import GlobalMenu
from archinstoo.lib.hardware import SysInfo
from archinstoo.lib.host_services import accessibility_tools_in_use
from archinstoo.lib.installer import Installer
from archinstoo.lib.interactions.general_conf import (
	PostInstallationAction,
	select_post_installation,
)
from archinstoo.lib.models.device import (
	DiskLayoutType,
)
from archinstoo.lib.models.users import User
from archinstoo.lib.network.network_handler import install_network_config
from archinstoo.lib.output import debug, error, info
from archinstoo.lib.pm.aur import run_grimoire_installation
from archinstoo.lib.profile.profiles_handler import ProfileHandler
from archinstoo.lib.tui import Tui
from archinstoo.lib.tui.progress import run_steps

if TYPE_CHECKING:
	from collections.abc import Iterator

	from archinstoo.lib.args import ArchConfigHandler
	from archinstoo.lib.cli import Arguments
	from archinstoo.lib.tui.progress import Step


def show_menu(config: ArchConfig, args: Arguments) -> None:
	with Tui():
		global_menu = GlobalMenu(config, args.skip_boot, advanced=args.advanced)

		if not args.advanced:
			global_menu.set_enabled('aur_packages', False)
			global_menu.set_enabled('custom_commands', False)

		global_menu.run(additional_title='- Guided mode')


def install_steps(
	installation: Installer,
	handler: ArchConfigHandler,
	profile_handler: ProfileHandler,
) -> Iterator[Step]:
	# the install in order: a label for --pretty and what it runs. Listed whole
	# before the first one runs, so the conditions read the config alone
	config = handler.config
	args = handler.args
	users = config.auth_config.users if config.auth_config else []
	locale_config = config.locale_config
	pre_mounted = (
		config.disk_config is not None
		and config.disk_config.config_type == DiskLayoutType.Pre_mount
	)

	# Mount all the drives to the desired mountpoint
	if not pre_mounted:
		yield 'Mounting the disks', installation.mount_ordered_layout
	# checks services (ntp, keyring sync)
	yield 'Checking time and keyring', installation.sanity_check

	if (
		not pre_mounted
		and config.disk_config
		and config.disk_config.disk_encryption
	):
		# generate encryption key files for the mounted luks devices
		yield 'Disk encryption keys', installation.generate_key_files

	if pacman_config := config.pacman_config:
		yield (
			'Mirrors',
			partial(
				installation.set_mirrors, pacman_config, on_target=False
			),
		)

	if args.skip_base:
		yield 'System settings', partial(_configure_shipped_base, installation)
	else:
		yield (
			'Base system',
			partial(
				installation.minimal_installation,
				mkinitcpio=not config.bootloader_config
				or not config.bootloader_config.uki,
				hostname=config.hostname,
				locale_config=locale_config,
				timezone=config.timezone,
			),
		)

	# right after base: the target's cryptenroll and libfido2 do it, and
	# the user is still watching for the touch prompt
	if config.disk_config and config.disk_config.encryption.fido2_device:
		yield 'FIDO2 token', installation.enroll_fido2

	if pacman_config:
		yield (
			'Pacman config',
			partial(
				installation.set_mirrors, pacman_config, on_target=True
			),
		)

	if config.swap and config.swap.enabled:
		yield 'Swap', partial(installation.setup_swap, config.swap)

	if config.sysctl and config.sysctl.enabled:
		yield 'Sysctl', partial(installation.setup_sysctl, config.sysctl)

	# Create users before applications i.e audio needs
	# user(s) for pipewire config
	if config.auth_config and users:
		yield (
			'Users',
			partial(
				installation.create_users,
				users,
				config.auth_config.privilege_escalation,
			),
		)
		yield 'Shells', partial(install_shells, installation, users)

	# Install applications before bootloader so kernel params (e.g.
	# AppArmor LSM) are included
	if app_config := config.app_config:
		yield (
			'Applications',
			partial(
				install_applications,
				installation,
				app_config,
				users if config.auth_config else None,
			),
		)

	# before the bootloader: grub-btrfs ships
	# /etc/grub.d/41_snapshots-btrfs, and grub-mkconfig only runs once, so
	# the snapshots submenu is in grub.cfg from the first boot (and in every
	# rolled-back grub.cfg)
	boot_config = config.bootloader_config
	if config.disk_config and config.disk_config.btrfs_snapshot_type():
		yield (
			'Snapshots',
			partial(
				installation.setup_btrfs_snapshot,
				boot_config.bootloader if boot_config else None,
			),
		)

	if boot_config and boot_config.bootloader:
		yield 'Bootloader', partial(installation.add_bootloader, boot_config)

	# If user selected to copy the current ISO network configuration
	# Perform a copy of the config
	if network_config := config.network_config:
		yield (
			'Network',
			partial(
				install_network_config,
				network_config,
				installation,
				config.profile_config,
			),
		)

	# note we add these before profiles as they might affect vulkan-driver
	if config.kernel_headers and not args.skip_base:
		headers = [f'{kernel}-headers' for kernel in config.kernels]
		yield (
			'Kernel headers',
			partial(installation.add_additional_packages, headers),
		)

	# before the profiles, as some desktops need the driver to satisfy deps
	# (vulkan-driver virtual group). Independent of them too: a headless box
	# picks a driver and never selects a profile.
	if config.gfx_driver:
		yield (
			'Graphics driver',
			partial(
				profile_handler.install_gfx_driver,
				installation,
				config.gfx_driver,
				config.gfx_packages,
			),
		)

	if profile_config := config.profile_config:
		yield (
			'Profile',
			partial(
				profile_handler.install_profile_config,
				installation,
				profile_config,
			),
		)

		# Set graphical keyboard config (Xorg + Wayland) for
		# any graphical profile
		if (
			profile_config.profiles
			and profile_config.display_servers()
			and locale_config
		):
			yield (
				'Keyboard',
				partial(installation.set_keyboard, locale_config),
			)

		yield (
			'Profile setup',
			partial(
				profile_handler.provision_profiles,
				installation,
				profile_config,
				users,
			),
		)

	if config.packages:
		yield (
			'Additional packages',
			partial(installation.add_additional_packages, config.packages),
		)

	if config.ntp:
		yield (
			'Time sync',
			partial(installation.enable_service, 'systemd-timesyncd'),
		)

	if accessibility_tools_in_use():
		yield 'Accessibility', partial(installation.enable_service, 'espeakup')

	if config.auth_config and config.auth_config.root_enc_password:
		root_user = User('root', config.auth_config.root_enc_password, False)
		yield (
			'Root password',
			partial(installation.set_user_password, root_user),
		)

		if config.auth_config.lock_root_account:
			yield 'Root account', installation.lock_root_account

	# We run the next defs last because they might depend on anything above
	if config.aur_packages and config.auth_config:
		yield (
			'AUR packages',
			partial(
				run_grimoire_installation,
				config.aur_packages,
				installation,
				config.auth_config,
			),
		)

	# If the user provided a list of services to be enabled
	# This might include system wide services or user specific
	if services := config.services:
		yield (
			'Services',
			partial(installation.enable_services_from_config, services),
		)

	# If the user provided custom commands to be run post-installation
	if args.advanced and (cc := config.custom_commands):
		yield (
			'Custom commands',
			partial(run_custom_user_commands, installation, cc),
		)

	if not args.skip_fstab:
		yield 'Fstab', installation.genfstab


def _configure_shipped_base(installation: Installer) -> None:
	# the target ships base, kernel and initramfs: settings only
	config = installation.handler.config
	if config.locale_config:
		installation.set_vconsole(config.locale_config)
	installation.configure_system(
		config.hostname, config.locale_config, config.timezone
	)
	installation.set_helper_flag('base', True)


def perform_installation(
	handler: ArchConfigHandler,
	device_handler: DeviceHandler,
	profile_handler: ProfileHandler,
) -> None:
	# Performs the installation steps on a block device.
	# Only requirement is that the block devices are
	# formatted and setup prior to entering this function.
	config = handler.config
	args = handler.args

	start_time = time.monotonic()
	info('Starting installation...')

	if not config.disk_config:
		error('No disk configuration provided')
		return

	disk_config = config.disk_config
	mountpoint = disk_config.mountpoint or args.mountpoint

	with Installer(
		mountpoint,
		disk_config,
		handler=handler,
		device_handler=device_handler,
	) as installation:
		steps = list(install_steps(installation, handler, profile_handler))
		run_steps(steps, args.pretty)

		debug(f'Disk states after installing:\n{disk_layouts()}')

		if args.silent:
			# nobody to pick an action, and rebooting here would cut the
			# caller off mid-script: leave the system up and let it decide
			elapsed_time = time.monotonic() - start_time
			action = PostInstallationAction.EXIT
		else:
			with Tui():
				elapsed_time = time.monotonic() - start_time
				action = select_post_installation(elapsed_time)

		info(f'Installation completed in {elapsed_time:.0f}s')

		# after the menu so the log captures everything up to the action, and
		# before reboot/poweroff since those kill the process before __exit__
		installation.sync_artifacts()

		match action:
			case PostInstallationAction.EXIT:
				pass
			case PostInstallationAction.REBOOT:
				info('Rebooting...')
				if rc := subprocess.run(
					['reboot'],  # noqa: S607 - systemd shutdown shim from $PATH
					check=False,
				).returncode:
					error(f'reboot exited {rc}')
			case PostInstallationAction.POWEROFF:
				info('Powering off...')
				if rc := subprocess.run(
					['poweroff'],  # noqa: S607 - systemd shutdown shim from $PATH
					check=False,
				).returncode:
					error(f'poweroff exited {rc}')
			case PostInstallationAction.CHROOT:
				try:
					drop_to_shell(installation.target)
				except Exception as e:
					error(f'Could not drop to shell: {e}')


def _validate_silent(config: ArchConfig) -> None:
	require_disk_config(config)

	# the menu runs these before it lets you start; unattended skipped them
	# entirely, so a bad pairing only showed up as a failed bootloader
	# install after pacstrap, or a system that installs and never boots
	if bootloader_errors := validate_bootloader(
		config.bootloader_config, config.disk_config, SysInfo.has_uefi()
	):
		for msg in bootloader_errors:
			error(f'invalid bootloader configuration: {msg}')
		raise SystemExit(1)


def main() -> None:
	handler = get_arch_config_handler()

	# built once at the entry point and passed through: both keep state
	device_handler = DeviceHandler()
	profile_handler = ProfileHandler()

	config = resolve_config(handler, show_menu, validate_silent=_validate_silent)

	if disk_config := config.disk_config:
		fs_handler = FilesystemHandler(
			disk_config, device_handler=device_handler
		)
		fs_handler.perform_filesystem_operations()

	perform_installation(handler, device_handler, profile_handler)
