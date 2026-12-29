from typing import TYPE_CHECKING, override

from archinstoo.lib.authentication.accounts import add_to_group
from archinstoo.lib.models.profile import (
	DisplayServer,
	GreeterType,
	ProfileType,
	seat_services,
)
from archinstoo.lib.output import debug
from archinstoo.lib.profile.base import Profile

if TYPE_CHECKING:
	from archinstoo.lib.installer import Installer
	from archinstoo.lib.models.users import User


class WaylandProfile(Profile):
	# seatd is incompatible with logind-based greeters (lightdm/sddm/gdm);
	# subclasses set their preferred non-seatd greeter here.
	_default_greeter_non_seatd: GreeterType = GreeterType.Lightdm

	def __init__(
		self,
		name: str = 'wayland',
		profile_type: ProfileType = ProfileType.Wayland,
	) -> None:
		super().__init__(
			name,
			profile_type,
		)

	@override
	def provision(self, install_session: Installer, users: list[User]) -> None:
		# compositors need seat membership to reach /run/seatd.sock (DRM/input)
		if self.uses_seatd:
			add_to_group(
				install_session,
				'seat',
				[user.username for user in users],
			)

	@property
	@override
	def services(self) -> list[str]:
		# a config can hand any profile the key: enabling a unit nothing
		# strapped aborts the install
		return [
			s for s in seat_services(self.seat_access) if s in self.packages
		]

	@property
	@override
	def default_greeter_type(self) -> GreeterType:
		if self.uses_seatd:
			debug(
				f'{self.name}: seatd selected, using Ly instead of '
				f'{self._default_greeter_non_seatd.value}'
			)
			# graphical greeters still hold DRM master at handoff, a seatd
			# compositor can't take the GPU. ly, greetd, cosmic-greeter
			# don't
			return GreeterType.Ly
		return self._default_greeter_non_seatd

	@override
	def preview_text(self) -> str:
		text = f'Type: {self.profile_type.value} (Wayland)'
		if packages := self.packages_text():
			text += f'\n{packages}'

		return text

	@override
	def display_servers(self) -> set[DisplayServer]:
		return {DisplayServer.Wayland}
