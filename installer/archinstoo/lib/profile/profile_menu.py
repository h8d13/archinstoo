from typing import override

from archinstoo.lib.menu.abstract_menu import CONFIG_KEY, AbstractSubMenu
from archinstoo.lib.menu.user_select import select_users_for
from archinstoo.lib.models.profile import GreeterType, ProfileType
from archinstoo.lib.profile.base import Profile
from archinstoo.lib.profile.config import ProfileConfiguration
from archinstoo.lib.profile.profiles_handler import ProfileHandler
from archinstoo.lib.tui.curses_menu import SelectMenu
from archinstoo.lib.tui.menu_item import MenuItem, MenuItemGroup
from archinstoo.lib.tui.prompts import prompt_choice, prompt_choices
from archinstoo.lib.tui.result import ResultType
from archinstoo.lib.tui.types import Alignment, FrameProperties


class ProfileMenu(AbstractSubMenu[ProfileConfiguration]):
	def __init__(
		self,
		preset: ProfileConfiguration | None = None,
		users: list[str] | None = None,
	) -> None:
		self._users = users or []

		if preset:
			self._profile_config = preset
		else:
			self._profile_config = ProfileConfiguration()

		menu_options = self._define_menu_options()
		self._item_group = MenuItemGroup(menu_options, checkmarks=True)

		super().__init__(
			self._item_group,
			self._profile_config,
			allow_reset=True,
		)

	def _define_menu_options(self) -> list[MenuItem]:
		return [
			MenuItem(
				text='Type',
				action=self._select_profiles,
				value=self._profile_config.profiles,
				preview_action=self._preview_profiles,
				key='profiles',
			),
			MenuItem(
				text='Users',
				action=self._select_users,
				value=None,
				preview_action=self._prev_users,
				enabled=self._asks_users(self._profile_config.profiles),
				dependencies=['profiles'],
				key=f'{CONFIG_KEY}_users',
			),
			MenuItem(
				text='Customize packages',
				action=self._customize_packages,
				value=None,
				preview_action=self._prev_customize_packages,
				enabled=any(
					p.profile_type != ProfileType.Minimal
					for p in self._profile_config.profiles
				),
				dependencies=['profiles'],
				key=f'{CONFIG_KEY}_customize_packages',
			),
			MenuItem(
				text='Greeter',
				action=self.select_greeter,
				value=self._profile_config.greeter
				if self._profile_config.profiles
				and self._profile_config.is_greeter_supported()
				else None,
				enabled=bool(
					self._profile_config.profiles
					and self._profile_config.is_greeter_supported()
				),
				preview_action=self._prev_greeter,
				dependencies=['profiles'],
				key='greeter',
			),
		]

	@override
	def run(
		self, additional_title: str | None = None
	) -> ProfileConfiguration | None:
		super().run(additional_title=additional_title)
		return self._profile_config

	def _select_profiles(self, preset: list[Profile]) -> list[Profile]:
		before = {
			p.name: p.users
			for p in ProfileConfiguration(preset or []).per_user_profiles()
		}
		profiles = select_profiles(preset)
		# a skip hands back the preset: re-seeding would drop a picked greeter
		changed = profiles != preset

		if changed:
			self._ask_users(profiles, before)
		self._item_group.find_by_key(
			f'{CONFIG_KEY}_users'
		).enabled = self._asks_users(profiles)

		if profiles:
			# Check if any profile supports greeter
			supports_greeter = any(
				p.is_greeter_supported() for p in profiles
			)
			if not supports_greeter:
				self._item_group.find_by_key('greeter').enabled = False
				self._item_group.find_by_key('greeter').value = None
			else:
				greeter_item = self._item_group.find_by_key('greeter')
				greeter_item.enabled = True
				# Get default greeter from first desktop profile
				if changed or greeter_item.value is None:
					for p in profiles:
						if p.default_greeter_type:
							greeter_item.value = (
								p.default_greeter_type
							)
							break
		else:
			self._item_group.find_by_key('greeter').value = None

		customize_item = self._item_group.find_by_key(
			f'{CONFIG_KEY}_customize_packages'
		)
		if customize_item is not None:
			customize_item.enabled = any(
				p.profile_type != ProfileType.Minimal for p in profiles
			)

		return profiles

	def _profiles(self) -> list[Profile]:
		profiles: list[Profile] | None = self._item_group.find_by_key(
			'profiles'
		).value
		return profiles or []

	def _asks_users(self, profiles: list[Profile]) -> bool:
		return len(self._users) > 1 and bool(
			ProfileConfiguration(profiles).per_user_profiles()
		)

	def _ask_users(
		self, profiles: list[Profile], before: dict[str, list[str] | None]
	) -> None:
		# a profile picked again is a new object: before holds its answer
		for p in ProfileConfiguration(profiles).per_user_profiles():
			users = select_users_for(
				p.name, self._users, before.get(p.name, p.users)
			)
			if users is not None:
				p.custom_settings['users'] = users

	def _select_users(self, _preset: None = None) -> None:
		self._ask_users(self._profiles(), {})

	def _prev_users(self, _item: MenuItem) -> str | None:
		return '\n'.join(p.selection_text() for p in self._profiles())

	def select_greeter(
		self, preset: GreeterType | None = None
	) -> GreeterType | None:
		profile = next(
			(p for p in self._profiles() if p.is_greeter_supported()), None
		)
		return select_greeter(profile=profile, preset=preset)

	def _customize_packages(self, _preset: None = None) -> None:
		profiles = self._profiles()
		targets = [
			p
			for pr in profiles
			for p in [pr, *(pr.current_selection or [])]
		]

		for profile in targets:
			pkgs = profile.packages
			if not pkgs:
				continue

			excluded = set(
				profile.custom_settings.get('excluded_packages') or []
			)
			kept = prompt_choices(
				[MenuItem(p, value=p) for p in sorted(pkgs)],
				[p for p in pkgs if p not in excluded],
				header='Toggle packages to install\n',
				frame=profile.name,
			)
			profile.custom_settings['excluded_packages'] = [
				p for p in pkgs if p not in kept
			] or None

	def _prev_customize_packages(self, _item: MenuItem) -> str | None:
		profiles = self._profiles()
		excluded = sorted(
			{
				pkg
				for pr in profiles
				for p in [pr, *(pr.current_selection or [])]
				for pkg in (
					p.custom_settings.get('excluded_packages') or []
				)
			}
		)
		if not excluded:
			return 'No packages excluded'
		return 'Excluded packages:\n' + '\n'.join(
			f'\t- {pkg}' for pkg in excluded
		)

	def _prev_greeter(self, item: MenuItem) -> str | None:
		if item.value:
			return f'Greeter: {item.value.value}'
		return None

	def _preview_profiles(self, item: MenuItem) -> str | None:
		profiles: list[Profile] = item.value or []
		text = ''

		if profiles:
			text += 'Selected profiles: '
			text += ', '.join([p.name for p in profiles]) + '\n'

			for profile in profiles:
				if picks := profile.selection_text():
					text += f'  {profile.name}: {picks}\n'

			# Collect all packages
			all_packages: set[str] = set()
			for profile in profiles:
				if profile.packages:
					all_packages.update(profile.packages)
				for sub in profile.current_selection:
					if sub.packages:
						all_packages.update(sub.packages)

			if all_packages:
				text += 'Installed packages:\n'
				for pkg in sorted(all_packages):
					text += f'\t- {pkg}\n'

			if text:
				return text

		return None


def select_greeter(
	profile: Profile | None = None,
	preset: GreeterType | None = None,
) -> GreeterType | None:
	if not profile or profile.is_greeter_supported():
		items = [MenuItem(g.value, value=g) for g in GreeterType]
		items.append(MenuItem(text='None', value=None))

		default: GreeterType | None = None
		if preset is not None:
			default = preset
		elif profile is not None:
			default_greeter = profile.default_greeter_type
			default = default_greeter or None

		return prompt_choice(
			items, preset, frame='Greeter', default=default, sort_items=True
		)

	return None


def select_profiles(
	current_profiles: list[Profile] | None = None,
	header: str | None = None,
	allow_reset: bool = True,
	profile_handler: ProfileHandler | None = None,
) -> list[Profile]:
	handler = profile_handler or ProfileHandler()
	top_level_profiles = handler.get_top_level_profiles()

	if header is None:
		header = 'Select one or more profiles (Desktop + Server supported)\n'

	items = [MenuItem(p.name, value=p) for p in top_level_profiles]
	group = MenuItemGroup(items, sort_items=True)

	if current_profiles:
		for profile in current_profiles:
			group.set_selected_by_value(profile)

	result = SelectMenu[Profile](
		group,
		header=header,
		allow_reset=allow_reset,
		allow_skip=True,
		multi=True,
		alignment=Alignment.CENTER,
		frame=FrameProperties.min('Profiles'),
	).run()

	match result.type_:
		case ResultType.Reset:
			handler.reset_top_level_profiles()
			return []
		case ResultType.Skip:
			return current_profiles or []
		case ResultType.Selection:
			selected_profiles: list[Profile] = result.get_values()

			# Call do_on_select for each profile and filter out failed ones
			valid_profiles: list[Profile] = []
			for profile in selected_profiles:
				select_result = profile.do_on_select()

				if not select_result:
					continue

				match select_result:
					case select_result.NewSelection:
						valid_profiles.append(profile)
					case select_result.ResetCurrent:
						profile.reset()
					case select_result.SameSelection:
						valid_profiles.append(profile)

			# Reset profiles that were not selected
			handler.reset_top_level_profiles(exclude=valid_profiles)

			return valid_profiles
