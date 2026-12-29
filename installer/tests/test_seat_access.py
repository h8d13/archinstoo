# The seat_access choice is one string used three ways: package, service,
# menu default. These lock each use across every profile that offers it.
# https://github.com/archlinux/archinstall/issues/3467

from typing import TYPE_CHECKING

import pytest

from archinstoo.default_profiles import desktops
from archinstoo.default_profiles.desktops import select_seat_access
from archinstoo.default_profiles.desktops.dms import DmsProfile
from archinstoo.default_profiles.desktops.hyprland import HyprlandProfile
from archinstoo.default_profiles.desktops.labwc import LabwcProfile
from archinstoo.default_profiles.desktops.mangowm import MangowmProfile
from archinstoo.default_profiles.desktops.niri import NiriProfile
from archinstoo.default_profiles.desktops.noctalia import NoctaliaProfile
from archinstoo.default_profiles.desktops.river import RiverProfile
from archinstoo.default_profiles.desktops.sway import SwayProfile
from archinstoo.default_profiles.wayland import WaylandProfile
from archinstoo.lib.models.profile import SeatAccess
from archinstoo.lib.profile.profiles_handler import ProfileHandler
from archinstoo.lib.tui.result import Result, ResultType

if TYPE_CHECKING:
	from archinstoo.lib.tui.menu_item import MenuItemGroup

SEAT_PROFILES: list[type[WaylandProfile]] = [
	DmsProfile,
	HyprlandProfile,
	LabwcProfile,
	MangowmProfile,
	NiriProfile,
	NoctaliaProfile,
	RiverProfile,
	SwayProfile,
]


class FakeMenu:
	# stands in for SelectMenu: keeps every group it was built with, in order,
	# and accepts the preselected entry as Enter does, without a terminal
	groups: list[MenuItemGroup]

	def __init__(self, group: MenuItemGroup, **_: object) -> None:
		self.group = group
		FakeMenu.groups.append(group)

	@classmethod
	def __class_getitem__(cls, _: object) -> type[FakeMenu]:
		return cls

	def run(self) -> Result[object]:
		return Result(ResultType.Selection, self.group.default_item)


@pytest.fixture
def fake_menu(monkeypatch: pytest.MonkeyPatch) -> type[FakeMenu]:
	monkeypatch.setattr(desktops, 'SelectMenu', FakeMenu)
	monkeypatch.setattr(FakeMenu, 'groups', [], raising=False)
	return FakeMenu


@pytest.mark.parametrize('profile_cls', SEAT_PROFILES)
@pytest.mark.parametrize('seat', [*SeatAccess, None])
def test_only_the_chosen_seat_package_is_installed(
	profile_cls: type[WaylandProfile], seat: SeatAccess | None
) -> None:
	# enabling seatd.service without the seatd package exits 1 and aborts the
	# install; the logind path needs the polkit package for the same reason
	profile = profile_cls()
	if seat:
		profile.custom_settings['seat_access'] = seat.value

	placed = [s for s in SeatAccess if s.value in profile.packages]
	assert placed == ([seat] if seat else [])


@pytest.mark.parametrize(
	('saved', 'seat', 'label'),
	[
		# the saved-config and nvchecker token stays the package name
		('polkit', SeatAccess.logind, 'systemd-logind'),
		('seatd', SeatAccess.seatd, 'seatd'),
	],
)
def test_saved_choice_preselects_and_saves_plain_string(
	saved: str, seat: SeatAccess, label: str, fake_menu: type[FakeMenu]
) -> None:
	# custom_settings stores the plain string, the menu items carry the member
	picked = select_seat_access('Sway', saved)

	[group] = fake_menu.groups
	assert group.default_item is not None
	assert group.default_item.value is seat
	assert group.default_item.text == label
	# a StrEnum member would serialize fine but compare as a different type
	assert type(picked) is str
	assert picked == saved


@pytest.mark.parametrize(
	('seat', 'units'),
	[
		('seatd', ['seatd']),
		# polkit.service has no [Install], it is D-Bus activated
		('polkit', []),
		(None, []),
	],
)
def test_seat_unit_only_where_the_profile_places_the_package(
	seat: str | None, units: list[str]
) -> None:
	# a config can hand any Wayland profile the key. Gnome and Plasma place no
	# seat package: enabling a unit nothing strapped aborts the install
	wayland = [
		p for p in ProfileHandler().profiles if isinstance(p, WaylandProfile)
	]
	asking = {cls().name for cls in SEAT_PROFILES}
	assert {'gnome', 'kde-plasma'} <= {p.name for p in wayland} - asking

	for profile in wayland:
		profile.custom_settings['seat_access'] = seat
		assert set(profile.services) <= set(profile.packages), profile.name
		if profile.name in asking:
			assert profile.services == units, profile.name
