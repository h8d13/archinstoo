from typing import override

from archinstoo.default_profiles.xorg import XorgProfile
from archinstoo.lib.models.profile import GreeterType, ProfileType


class QtileProfile(XorgProfile):
	def __init__(self) -> None:
		super().__init__('qtile', ProfileType.WindowMgr)

	@property
	@override
	def packages(self) -> list[str]:
		return [
			'qtile',
			# bar renders as boxes without a scalable font
			'ttf-liberation',
			'python-dbus-fast',  # optdep qtile warns about on every start
			# the shipped "Qtile (Wayland)" session exits 1 without it
			'xorg-xwayland',
			# guess_terminal() ignores $TERMINAL, alacritty heads its list
			'alacritty',
		]

	@property
	@override
	def default_greeter_type(self) -> GreeterType:
		return GreeterType.Lightdm
