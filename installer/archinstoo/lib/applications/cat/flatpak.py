from typing import TYPE_CHECKING

from archinstoo.lib.exceptions import SysCallError
from archinstoo.lib.output import debug, warn

if TYPE_CHECKING:
	from archinstoo.lib.installer import Installer


class FlatpakApp:
	@property
	def packages(self) -> list[str]:
		# gtk: portal fallback (file chooser, screenshots) for desktops that
		# ship none
		return ['flatpak', 'xdg-desktop-portal-gtk']

	def install(self, install_session: Installer) -> None:
		debug('Installing flatpak')
		install_session.add_additional_packages(self.packages)

		conf = (
			install_session.target
			/ 'etc/xdg/xdg-desktop-portal/portals.conf'
		)
		conf.parent.mkdir(parents=True, exist_ok=True)
		if not conf.exists():
			# a <desktop>-portals.conf still wins, this catches WMs that
			# ship none
			conf.write_text('[preferred]\ndefault=gtk\n')

		try:
			install_session.arch_chroot(
				[
					'flatpak',
					'remote-add',
					'--if-not-exists',
					'flathub',
					'https://flathub.org/repo/flathub.flatpakrepo',
				]
			)
		except SysCallError as err:
			warn(
				'Could not add the flathub remote, add it '
				f'after first boot: {err}'
			)
