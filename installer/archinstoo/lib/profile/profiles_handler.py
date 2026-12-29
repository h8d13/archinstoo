import importlib.util
import inspect
from collections import Counter
from pathlib import Path
from textwrap import dedent
from typing import TYPE_CHECKING

from archinstoo.lib.authentication.accounts import add_to_group
from archinstoo.lib.models.graphics import GfxDriver, GfxPackage, dkms_packages
from archinstoo.lib.models.profile import (
	GreeterType,
	ProfileConfigurationSerialization,
	ProfileSerialization,
)
from archinstoo.lib.output import debug, error, info, warn
from archinstoo.lib.profile.base import Profile
from archinstoo.lib.profile.config import ProfileConfiguration

if TYPE_CHECKING:
	from types import ModuleType

	from archinstoo.lib.installer import Installer
	from archinstoo.lib.models.users import User

# greetd's stock config.toml runs the tty agreety greeter, so every front-end
# here replaces it wholesale. tuigreet reads the sessions each compositor ships
# and remembers the pick; regreet has no default config at all and needs the
# cage kiosk compositor around it
_GREETD_SESSION = {
	GreeterType.Tuigreet: (
		'tuigreet --time --remember --remember-session '
		'--sessions /usr/share/wayland-sessions'
	),
	GreeterType.Regreet: 'dbus-run-session cage -s -mlast -d -- regreet',
	# the session wrapper starts the bundled compositor, then the greeter in it
	GreeterType.Noctalia: '/usr/bin/noctalia-greeter-session',
	# the package ships a sway config that starts nwg-hello and exits with it
	GreeterType.NwgHello: 'sway -c /etc/nwg-hello/sway-config',
}


def one_shell[P: Profile](profiles: list[P]) -> list[P]:
	# shells provision the compositor config and start themselves: keep the
	# first picked, two would fight over both
	dropped = [p for p in profiles if p.is_shell_profile()][1:]
	if dropped:
		names = ', '.join(p.name for p in dropped)
		warn(f'One shell per install, dropping: {names}')
	return [p for p in profiles if p not in dropped]


class ProfileHandler:
	def __init__(self) -> None:
		self._profiles: list[Profile] | None = None

	def to_json(self, profile: Profile | None) -> ProfileSerialization:
		# Serialize the selected profile setting to JSON
		data: ProfileSerialization = {}

		if profile is not None:
			data = {
				'main': profile.name,
				'details': [
					profile.name
					for profile in profile.current_selection
				],
				'custom_settings': {
					profile.name: profile.custom_settings
					for profile in profile.current_selection
				},
			}
			if profile.custom_path is not None:
				data['path'] = profile.custom_path

		return data

	def parse_profile_config(
		self, profile_config: ProfileSerialization
	) -> Profile | None:
		# Deserialize JSON configuration for profile
		profile: Profile | None = None

		# the order of these is important, we want to
		# load the custom profile file first so that we can then apply
		# whatever was specified in the main/detail sections
		custom_profiles: list[Profile] = []

		if custom_path := profile_config.get('path', None):
			local_path = Path(custom_path)

			# local files only: a profile is code run as root, fetch and
			# read it yourself first (see examples/custom.py)
			if local_path.is_file():
				custom_profiles = self._process_profile_file(local_path)
				self.remove_custom_profiles(custom_profiles)
				self.add_custom_profiles(custom_profiles)
				info(
					f'Loaded {len(custom_profiles)} '
					f'custom profile(s) from {local_path}'
				)
			else:
				error(f'Custom profile file not found: {local_path}')

		if main := profile_config.get('main', None):
			profile = self.get_profile_by_name(main)
		elif len(custom_profiles) == 1:
			profile = custom_profiles[0]

		if not profile:
			return None

		profile.custom_path = custom_path

		valid_sub_profiles: list[Profile] = []
		invalid_sub_profiles: list[str] = []

		for detail in filter(None, profile_config.get('details') or []):
			sub_profile = self.get_profile_by_name(detail)
			# a main is no selection: one under itself, or two under each
			# other, would recurse in every walk of the selection
			if (
				sub_profile
				and sub_profile is not profile
				and not sub_profile.current_selection
			):
				valid_sub_profiles.append(sub_profile)
			else:
				invalid_sub_profiles.append(detail)

		if invalid_sub_profiles:
			info(
				'Not a profile to select, skipped: '
				f'{", ".join(invalid_sub_profiles)}'
			)

		profile.current_selection = one_shell(valid_sub_profiles)

		# on top of the profile's own defaults: a config naming some keys keeps
		# the rest, the compositor of dms and noctalia among them. A null or
		# '' is an unset key, the way jsonify saves one: strip_none does not
		# reach into the profiles list
		custom_settings = profile_config.get('custom_settings') or {}
		for sub_profile in valid_sub_profiles:
			settings = custom_settings.get(sub_profile.name) or {}
			sub_profile.custom_settings |= {
				key: value
				for key, value in settings.items()
				if value is not None and value != ''  # noqa: PLC1901 - value is Any
			}

		return profile

	def config_json(
		self, config: ProfileConfiguration
	) -> ProfileConfigurationSerialization:
		return {
			'profiles': [self.to_json(p) for p in config.profiles],
			'greeter': config.greeter.value if config.greeter else None,
		}

	def parse_config(
		self, arg: ProfileConfigurationSerialization
	) -> ProfileConfiguration:
		profiles = [
			profile
			for profile_data in arg.get('profiles', [])
			if (profile := self.parse_profile_config(profile_data))
		]

		greeter = arg.get('greeter', None)

		config = ProfileConfiguration(
			profiles,
			GreeterType(greeter) if greeter else None,
		)

		# the menu gates this on the selection; a hand-written config does not,
		# and install_profile_config would drop it without a word after pacstrap
		# had already run
		if config.greeter and not config.is_greeter_supported():
			warn(
				f'Greeter {config.greeter.value} in the config: no '
				'selected profile supports one, it will be skipped'
			)

		return config

	@property
	def profiles(self) -> list[Profile]:
		# List of all available default_profiles
		self._profiles = self._profiles or self._find_available_profiles()
		return self._profiles

	def add_custom_profiles(self, profiles: Profile | list[Profile]) -> None:
		if not isinstance(profiles, list):
			profiles = [profiles]

		for profile in profiles:
			self.profiles.append(profile)

		self._verify_unique_profile_names(self.profiles)

	def remove_custom_profiles(self, profiles: Profile | list[Profile]) -> None:
		if not isinstance(profiles, list):
			profiles = [profiles]

		remove_names = [p.name for p in profiles]
		self._profiles = [
			p for p in self.profiles if p.name not in remove_names
		]

	def get_profile_by_name(self, name: str) -> Profile | None:
		return next(filter(lambda x: x.name == name, self.profiles), None)

	def get_top_level_profiles(self) -> list[Profile]:
		return [p for p in self.profiles if p.is_top_level_profile()]

	def get_server_profiles(self) -> list[Profile]:
		return [p for p in self.profiles if p.is_server_type_profile()]

	def get_desktop_profiles(self) -> list[Profile]:
		return [p for p in self.profiles if p.is_desktop_type_profile()]

	def install_greeter(
		self, install_session: Installer, greeter: GreeterType
	) -> None:
		# what each greeter pulls and runs lives on GreeterType; only the
		# per-greeter configuration below is this function's own business
		info(f'Installing greeter {greeter.value}', step=True)
		install_session.add_additional_packages(greeter.packages)
		install_session.enable_service(greeter.services)

		if disable := greeter.disabled_services:
			install_session.disable_service(disable)

		# slick-greeter requires a config change
		if greeter == GreeterType.LightdmSlick:
			path = install_session.target.joinpath(
				'etc/lightdm/lightdm.conf'
			)
			filedata = path.read_text()

			if '#greeter-session=example-gtk-gnome' not in filedata:
				warn(
					f'{path}: greeter-session marker not '
					'found, slick-greeter not activated'
				)
			else:
				debug(f'Setting greeter-session in {path}')
				path.write_text(
					filedata.replace(
						'#greeter-session=example-gtk-gnome',
						'greeter-session=lightdm-slick-greeter',
					)
				)

		if command := _GREETD_SESSION.get(greeter):
			debug(f'Writing greetd session config: {command}')
			path = install_session.target.joinpath('etc/greetd/config.toml')
			path.write_text(
				dedent(f"""\
					[terminal]
					vt = 1

					[default_session]
					command = "{command}"
					user = "greeter"
				""")
			)

		# regreet (cage), noctalia and nwg-hello (sway) run their compositor
		# as the greeter user; only seatd ships the seat group, logind needs
		# no membership
		if greeter in {
			GreeterType.Regreet,
			GreeterType.Noctalia,
			GreeterType.NwgHello,
		}:
			add_to_group(install_session, 'seat', ['greeter'])

	def install_gfx_driver(
		self,
		install_session: Installer,
		driver: GfxDriver,
		custom: list[GfxPackage] | None = None,
	) -> None:
		debug(f'Installing GFX driver: {driver.value}')

		if driver is GfxDriver.Custom:
			driver_pkgs = dkms_packages(
				custom or [], install_session.kernels
			)
		else:
			driver_pkgs = driver.gfx_packages(install_session.kernels)

		if GfxPackage.NvidiaOpenDkms in driver_pkgs:
			debug(
				'Non-standard kernel selected, installing '
				f'DKMS variant of {driver.value}'
			)
			headers = [
				f'{kernel}-headers'
				for kernel in install_session.kernels
			]
			install_session.add_additional_packages(headers)

		install_session.add_additional_packages([p.value for p in driver_pkgs])

	def install_profile_config(
		self,
		install_session: Installer,
		profile_config: ProfileConfiguration,
	) -> None:
		if not profile_config.profiles:
			debug('No profiles selected, skipping profile installation')
			return

		for server in profile_config.display_servers():
			install_session.add_additional_packages(server.packages())

		# Install all selected profiles AFTER
		for profile in profile_config.profiles:
			profile.install(install_session)

		# Install greeter if any profile supports it
		if profile_config.greeter and profile_config.is_greeter_supported():
			self.install_greeter(install_session, profile_config.greeter)

	def provision_profiles(
		self,
		install_session: Installer,
		profile_config: ProfileConfiguration,
		users: list[User],
	) -> None:
		for profile in profile_config.profiles:
			profile.post_install(install_session)
			profile.provision(install_session, users)

	def _load_profile_class(self, module: ModuleType) -> list[Profile]:
		# Load all default_profiles defined in a module
		profiles = []
		for v in module.__dict__.values():
			if isinstance(v, type) and v.__module__ == module.__name__:
				bases = inspect.getmro(v)

				if Profile in bases:
					try:
						cls_ = v()
						if isinstance(cls_, Profile):
							profiles.append(cls_)
					except Exception:
						debug(
							f'Cannot import {module}, it '
							'does not appear to be a '
							'Profile class'
						)

		return profiles

	def _verify_unique_profile_names(self, profiles: list[Profile]) -> None:
		# All profile names have to be unique, this function will verify
		# that the provided list contains only
		# default_profiles with unique names
		counter = Counter([p.name for p in profiles])
		duplicates = [x for x in counter.items() if x[1] != 1]

		if len(duplicates) > 0:
			err = (
				'Profiles must have unique name, but profile '
				'definitions with duplicate name found: '
				f'{duplicates[0][0]}'
			)
			error(err)
			raise SystemExit(1)

	def _process_profile_file(self, file: Path) -> list[Profile]:
		# Process a file for profile definitions
		if not file.is_file():
			info(f'Cannot find profile file {file}')
			return []

		name = file.name.removesuffix(file.suffix)

		try:
			if spec := importlib.util.spec_from_file_location(name, file):
				imported = importlib.util.module_from_spec(spec)
				if spec.loader is not None:
					spec.loader.exec_module(imported)
					return self._load_profile_class(imported)
		except Exception as e:
			error(f'Unable to parse file {file}: {e}')

		return []

	def _find_available_profiles(self) -> list[Profile]:
		# Search the profile path for profile definitions
		profiles_path = Path(__file__).parents[2] / 'default_profiles'
		profiles = []
		# sorted: the discovery order is the menu order, and schema.toml is
		# generated from it, so it cannot ride on the filesystem's dirent order
		for file in sorted(profiles_path.glob('**/*.py')):
			# ignore the abstract default_profiles classes
			# and wayland standalone
			if file.name in {'profile.py', 'wayland.py'}:
				continue
			profiles += self._process_profile_file(file)

		self._verify_unique_profile_names(profiles)
		return profiles

	def reset_top_level_profiles(
		self, exclude: list[Profile] | None = None
	) -> None:
		# Reset all top level profile configurations, this is usually necessary
		# when a new top level profile is selected
		if exclude is None:
			exclude = []

		excluded_profiles = [p.name for p in exclude]
		for profile in self.get_top_level_profiles():
			if profile.name not in excluded_profiles:
				profile.reset()
