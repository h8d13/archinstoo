# profiles and audio are picked for some users: groups, home files and sound
# reach only those, packages and services stay system-wide.
from typing import TYPE_CHECKING

import pytest

from archinstoo.lib.applications.application_handler import provision_applications
from archinstoo.lib.installer import Installer
from archinstoo.lib.models.applications import (
	ApplicationConfiguration,
	Audio,
	AudioConfiguration,
)
from archinstoo.lib.models.users import User
from archinstoo.lib.profile.config import ProfileConfiguration
from archinstoo.lib.profile.profiles_handler import ProfileHandler

if TYPE_CHECKING:
	from pathlib import Path

	from archinstoo.lib.profile.base import Profile


def _pick(handler: ProfileHandler, name: str) -> Profile:
	profile = handler.get_profile_by_name(name)
	assert profile is not None
	return profile


def _bob_and_alice() -> list[User]:
	return [User('bob', None, False), User('alice', None, False)]


@pytest.mark.parametrize(
	('docker', 'sway'),
	[
		(['bob'], ['alice']),
		([], ['bob', 'alice']),
		# never asked, as in a config saved before there was a choice
		(None, None),
	],
)
def test_provision_reaches_the_users_the_profile_is_for(
	docker: list[str] | None,
	sway: list[str] | None,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	groups: dict[str, list[str]] = {}
	xdg: list[str | None] = []
	session = Installer.__new__(Installer)
	monkeypatch.setattr(session, 'add_to_group', groups.__setitem__)
	monkeypatch.setattr(
		session, 'arch_chroot', lambda _, run_as=None: xdg.append(run_as)
	)

	handler = ProfileHandler()
	desktop, server = _pick(handler, 'desktop'), _pick(handler, 'server')
	desktop.current_selection = [_pick(handler, 'sway')]
	server.current_selection = [_pick(handler, 'docker')]
	desktop.current_selection[0].custom_settings = {
		'seat_access': 'seatd',
		'users': sway,
	}
	server.current_selection[0].custom_settings = {'users': docker}

	# through a saved config, as a resumed install does
	saved = handler.config_json(ProfileConfiguration([desktop, server]))
	fresh = ProfileHandler()
	fresh.provision_profiles(session, fresh.parse_config(saved), _bob_and_alice())

	everyone = ['bob', 'alice']
	seat = everyone if sway is None else sway
	assert groups == {
		'docker': everyone if docker is None else docker,
		'seat': seat,
	}
	assert xdg == seat


def test_only_profiles_with_a_per_user_part_are_asked_about() -> None:
	# nginx has nothing to set up for a user; i3 has no provision() either,
	# but the desktop profile creates the xdg dirs for it
	handler = ProfileHandler()
	desktop, server = _pick(handler, 'desktop'), _pick(handler, 'server')
	desktop.current_selection = [_pick(handler, 'i3-wm')]
	server.current_selection = [_pick(handler, n) for n in ('docker', 'nginx')]

	config = ProfileConfiguration([desktop, server])
	assert [p.name for p in config.per_user_profiles()] == ['i3-wm', 'docker']


@pytest.mark.parametrize(
	('users', 'disabled', 'linked'),
	[
		# everyone has it: the package defaults stay
		(None, False, []),
		(['bob', 'alice'], False, []),
		(['alice'], True, ['alice']),
		([], True, []),
	],
)
def test_sound_is_enabled_only_for_the_users_it_is_for(
	users: list[str] | None,
	disabled: bool,
	linked: list[str],
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	calls: list[list[str]] = []
	session = Installer.__new__(Installer)
	session.target = tmp_path
	monkeypatch.setattr(session, 'arch_chroot', calls.append)
	saved = ApplicationConfiguration(
		audio_config=AudioConfiguration(Audio.PIPEWIRE, users)
	).json()

	provision_applications(
		session, ApplicationConfiguration.parse_arg(saved), _bob_and_alice()
	)

	sockets = ['pipewire.socket', 'pipewire-pulse.socket']
	off = ['systemctl', '--global', 'disable', *sockets]
	assert (off in calls) is disabled
	links = {
		(p.relative_to(tmp_path / 'home').parts[0], p.name)
		for p in tmp_path.rglob('*.socket')
	}
	assert links == {(user, unit) for user in linked for unit in sockets}
