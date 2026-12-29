from typing import TYPE_CHECKING

from archinstoo.lib.hardware import SysInfo
from archinstoo.lib.host_services import accessibility_tools_in_use
from archinstoo.lib.models.packages import (
	ACCESSIBILITY_PACKAGES,
	ARCHPORTS_PACKAGES,
	BASE_PACKAGES,
	TER_FONT_PACKAGES,
)
from archinstoo.lib.output import debug

if TYPE_CHECKING:
	from archinstoo.lib.installer import Installer
	from archinstoo.lib.models.device import DiskLayoutConfiguration
	from archinstoo.lib.models.localization import LocaleConfiguration


def strap_base(
	installation: Installer,
	disk_config: DiskLayoutConfiguration,
	locale_config: LocaleConfiguration | None,
) -> None:
	# everything the first boot needs goes in one pacstrap
	packages = [
		*BASE_PACKAGES,
		*installation.handler.config.firmware.packages(),
		*installation.kernels,
		*disk_config.packages(),
	]

	# If using accessibility tools in the live environment, append those
	# to the packages list
	if accessibility_tools_in_use():
		packages.extend(ACCESSIBILITY_PACKAGES)

	if ucode := SysInfo.ucode():
		# the ucode package owns its image in /boot: an unowned
		# copy left on a reused /boot fails pacstrap with
		# "exists in filesystem"
		(installation.target / 'boot' / ucode).unlink(missing_ok=True)
		debug(f'Adding microcode package {ucode.stem}')
		packages.append(ucode.stem)
	else:
		debug('Archinstoo will not install any ucode.')

	if SysInfo.is_aarch64():
		packages.extend(ARCHPORTS_PACKAGES)

	if locale_config and locale_config.console_font.startswith('ter-'):
		packages.extend(TER_FONT_PACKAGES)

	# pacstrap resolves through the live conf set_mirrors rendered
	installation.pacman.strap(list(dict.fromkeys(packages)))
