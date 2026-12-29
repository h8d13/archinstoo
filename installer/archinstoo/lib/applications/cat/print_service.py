from typing import TYPE_CHECKING

from archinstoo.lib.output import debug

if TYPE_CHECKING:
	from archinstoo.lib.installer import Installer


class PrintServiceApp:
	@property
	def packages(self) -> list[str]:
		return [
			'cups',
			'system-config-printer',
			'cups-pk-helper',
			'ghostscript',
		]
		# PostScript interp https://github.com/archlinux/archinstall/issues/4595

	@property
	def services(self) -> list[str]:
		return [
			'cups',
			# cups discovers network printers through it, resolved can't
			# substitute
			# https://github.com/OpenPrinting/libcups/issues/81
			# not covered: .local via glibc (nss-mdns), pre-IPP printers
			# (hplip etc.)
			'avahi-daemon',
		]

	def install(self, install_session: Installer) -> None:
		debug('Installing print service')
		install_session.add_additional_packages(self.packages)
		install_session.enable_service(self.services)
