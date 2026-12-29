from typing import override

from archinstoo.default_profiles.wayland import WaylandProfile
from archinstoo.lib.models.profile import GreeterType, ProfileType


class GnomeProfile(WaylandProfile):
	def __init__(self) -> None:
		super().__init__('gnome', ProfileType.DesktopEnv)

	@property
	@override
	def packages(self) -> list[str]:
		# not the 'gnome' group: it pulls ~60 packages (games, maps, music...)
		return [
			'gnome-shell',
			'gnome-session',
			'gnome-terminal',
			'gnome-control-center',
			'gnome-settings-daemon',
			'nautilus',
			'xdg-desktop-portal-gnome',
			# Secret portal backend (org.freedesktop.secrets), gnome-
			# portals.conf names it, groups only optdep it
			'gnome-keyring',
			'gnome-tweaks',
		]

	@property
	@override
	def default_greeter_type(self) -> GreeterType:
		return GreeterType.Gdm
