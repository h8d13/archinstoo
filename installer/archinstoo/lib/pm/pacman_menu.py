import contextlib
from functools import partial
from typing import assert_never, override

from archinstoo.lib.hardware import SysInfo
from archinstoo.lib.menu.abstract_menu import AbstractSubMenu
from archinstoo.lib.menu.list_manager import ListManager
from archinstoo.lib.models.mirrors import (
	PACMAN_OPTIONS,
	CustomRepository,
	CustomServer,
	MirrorRegion,
	PacmanConfiguration,
	SignCheck,
	SignOption,
)
from archinstoo.lib.models.packages import Repository
from archinstoo.lib.output import FormattedOutput
from archinstoo.lib.pm.config import PacmanConfig
from archinstoo.lib.pm.mirrorlist import MirrorListHandler
from archinstoo.lib.tui.curses_menu import EditMenu, SelectMenu, Tui
from archinstoo.lib.tui.menu_item import MenuItem, MenuItemGroup
from archinstoo.lib.tui.prompts import prompt_choice, prompt_text, prompt_yes_no
from archinstoo.lib.tui.result import ResultType
from archinstoo.lib.tui.types import Alignment, FrameProperties


class CustomMirrorRepositoriesList(ListManager[CustomRepository]):
	def __init__(self, custom_repositories: list[CustomRepository]) -> None:
		self._actions = [
			'Add a custom repository',
			'Change custom repository',
			'Delete custom repository',
		]

		super().__init__(
			custom_repositories,
			[self._actions[0]],
			self._actions[1:],
			'',
		)

	@override
	def selected_action_display(self, selection: CustomRepository) -> str:
		return selection.name

	@override
	def handle_action(
		self,
		action: str,
		entry: CustomRepository | None,
		data: list[CustomRepository],
	) -> list[CustomRepository]:
		# list order is the order repos land in pacman.conf, so an edit keeps
		# its slot and only an add goes to the end
		if action == self._actions[0]:  # add
			if (
				new_repo := self._add_custom_repository(
					[d.name for d in data]
				)
			) is not None:
				data = [*data, new_repo]
		elif action == self._actions[1] and entry:  # modify repo
			taken = [d.name for d in data if d != entry]
			if (
				new_repo := self._add_custom_repository(taken, entry)
			) is not None:
				data = [new_repo if d == entry else d for d in data]
		elif action == self._actions[2] and entry:  # delete
			data = [d for d in data if d != entry]

		return data

	def _add_custom_repository(
		self,
		taken: list[str],
		preset: CustomRepository | None = None,
	) -> CustomRepository | None:
		name = prompt_text(
			'Repository name',
			preset=preset.name if preset else None,
			validator=lambda text: CustomRepository.name_error(
				text or '', taken
			),
		)
		if name is None:
			return preset

		header = f'Name: {name}'

		url = prompt_text('Url', header, preset.url if preset else None)
		if url is None:
			return preset

		header += f'\nUrl: {url}\n'
		prompt = f'{header}\nSelect signature check'

		sign_chk_items = [MenuItem(s.value, value=s) for s in SignCheck]
		sign_check = prompt_choice(
			sign_chk_items,
			preset.sign_check if preset else None,
			header=prompt,
			allow_skip=False,
		)

		header += f'Signature check: {sign_check.value}\n'
		prompt = f'{header}\nSelect signature option'

		sign_opt_items = [MenuItem(s.value, value=s) for s in SignOption]
		sign_opt = prompt_choice(
			sign_opt_items,
			preset.sign_option if preset else None,
			header=prompt,
			allow_skip=False,
		)

		header += f'Signature option: {sign_opt.value}\n'
		prompt = (
			f'{header}\nPriority? (placed above [core], overrides '
			'official packages of the same name)'
		)

		# a local cache only pays off if pacman reads it before the network
		priority_default = (
			preset.priority if preset else url.startswith('file://')
		)
		priority = prompt_yes_no(prompt, priority_default, allow_skip=False)

		return CustomRepository(name, url, sign_check, sign_opt, priority)


class CustomMirrorServersList(ListManager[CustomServer]):
	def __init__(self, custom_servers: list[CustomServer]) -> None:
		self._actions = [
			'Add a custom server',
			'Change custom server',
			'Delete custom server',
		]

		super().__init__(
			custom_servers,
			[self._actions[0]],
			self._actions[1:],
			'',
		)

	@override
	def selected_action_display(self, selection: CustomServer) -> str:
		return selection.url

	@override
	def handle_action(
		self,
		action: str,
		entry: CustomServer | None,
		data: list[CustomServer],
	) -> list[CustomServer]:
		if action == self._actions[0]:  # add
			if (new_server := self._add_custom_server()) is not None:
				data = [d for d in data if d.url != new_server.url]
				data += [new_server]
		elif action == self._actions[1] and entry:  # modify repo
			if (new_server := self._add_custom_server(entry)) is not None:
				data = [d for d in data if d.url != entry.url]
				data += [new_server]
		elif action == self._actions[2] and entry:  # delete
			data = [d for d in data if d != entry]

		return data

	def _add_custom_server(
		self, preset: CustomServer | None = None
	) -> CustomServer | None:
		uri = prompt_text('Server url', preset=preset.url if preset else None)
		return preset if uri is None else CustomServer(uri)


class PacmanMenu(AbstractSubMenu[PacmanConfiguration]):
	def __init__(
		self,
		preset: PacmanConfiguration | None = None,
	) -> None:
		if preset:
			self._mirror_config = preset
		else:
			self._mirror_config = PacmanConfiguration(
				custom_repositories=PacmanConfig.get_existing_custom_repos()
			)

		self._mirror_handler = MirrorListHandler()
		menu_options = self._define_menu_options()
		self._item_group = MenuItemGroup(menu_options, checkmarks=True)

		super().__init__(
			self._item_group,
			config=self._mirror_config,
			allow_reset=True,
		)

	def _define_menu_options(self) -> list[MenuItem]:
		# x86_64 only: Arch Ports uses the Server lines of its pacman.conf
		regions = [
			MenuItem(
				text='Select regions',
				action=partial(
					select_mirror_regions,
					mirror_list_handler=self._mirror_handler,
				),
				value=self._mirror_config.mirror_regions,
				preview_action=self._prev_regions,
				key='mirror_regions',
			),
		]
		return (regions if SysInfo.is_x86_64() else []) + [
			MenuItem(
				text='Optional repositories',
				action=select_optional_repositories,
				value=[],
				preview_action=self._prev_additional_repos,
				key='optional_repositories',
			),
			MenuItem(
				text='Add custom repository',
				action=select_custom_mirror,
				value=self._mirror_config.custom_repositories,
				preview_action=self._prev_custom_mirror,
				key='custom_repositories',
			),
			MenuItem(
				text='Add custom servers',
				action=add_custom_mirror_servers,
				value=self._mirror_config.custom_servers,
				preview_action=self._prev_custom_servers,
				key='custom_servers',
			),
			MenuItem(
				text='Pacman misc options',
				action=select_pacman_options,
				value=self._mirror_config.pacman_options,
				preview_action=self._prev_pacman_options,
				key='pacman_options',
			),
			MenuItem(
				text='Parallel Downloads',
				action=set_parallel_downloads,
				value=self._mirror_config.parallel_downloads,
				preview_action=self._prev_parallel_downloads,
				key='parallel_downloads',
				value_validator=lambda v: v != 5,
			),
		]

	def _prev_regions(self, item: MenuItem) -> str:
		regions = item.get_value()

		output = ''
		for region in regions:
			output += f'{region.name}\n'

			for url in region.urls:
				output += f' - {url}\n'

			output += '\n'

		return output

	def _prev_additional_repos(self, item: MenuItem) -> str | None:
		if item.value:
			repositories: list[Repository] = item.value
			repos = ', '.join([repo.value for repo in repositories])
			return f'Additional repositories: {repos}'
		return None

	def _prev_custom_mirror(self, item: MenuItem) -> str | None:
		if not item.value:
			return None

		custom_mirrors: list[CustomRepository] = item.value
		output = FormattedOutput.as_table(custom_mirrors)
		return output.strip()

	def _prev_custom_servers(self, item: MenuItem) -> str | None:
		if not item.value:
			return None

		custom_servers: list[CustomServer] = item.value
		output = '\n'.join([server.url for server in custom_servers])
		return output.strip()

	def _prev_pacman_options(self, item: MenuItem) -> str | None:
		if not item.value:
			return None

		options: list[str] = item.value
		return '\n'.join(options)

	def _prev_parallel_downloads(self, item: MenuItem) -> str | None:
		if not item.value:
			return None
		return str(item.value)

	@override
	def run(self, additional_title: str | None = None) -> PacmanConfiguration:
		super().run(additional_title=additional_title)
		return self._mirror_config


def select_mirror_regions(
	preset: list[MirrorRegion],
	mirror_list_handler: MirrorListHandler | None = None,
) -> list[MirrorRegion]:
	handler = mirror_list_handler or MirrorListHandler()

	if not handler.is_loaded():
		Tui.print('Loading mirror regions...', clear_screen=True)

	handler.load_mirrors()
	available_regions = handler.get_mirror_regions()

	if not available_regions:
		return []

	preset_regions = [region for region in available_regions if region in preset]

	items = [MenuItem(region.name, value=region) for region in available_regions]
	group = MenuItemGroup(items, sort_items=True)

	group.set_selected_by_value(preset_regions)

	result = SelectMenu[MirrorRegion](
		group,
		alignment=Alignment.CENTER,
		frame=FrameProperties.min('Mirror regions'),
		allow_reset=True,
		allow_skip=True,
		multi=True,
	).run()

	match result.type_:
		case ResultType.Skip:
			return preset_regions
		case ResultType.Reset:
			return []
		case ResultType.Selection:
			return result.get_values()


def add_custom_mirror_servers(
	preset: list[CustomServer] | None = None,
) -> list[CustomServer]:
	return CustomMirrorServersList(preset or []).run()


def select_custom_mirror(
	preset: list[CustomRepository] | None = None,
) -> list[CustomRepository]:
	return CustomMirrorRepositoriesList(preset or []).run()


def optional_repositories() -> list[Repository]:
	# the commented-out sections of the port's pacman.conf
	if SysInfo.is_x86_64():
		return [
			Repository.Multilib,
			Repository.MultilibTesting,
			Repository.CoreTesting,
			Repository.ExtraTesting,
		]
	# Arch Ports: forge ships enabled
	return [Repository.CoreTesting, Repository.ExtraTesting]


def select_optional_repositories(preset: list[Repository]) -> list[Repository]:
	items = [MenuItem(r.value, value=r) for r in optional_repositories()]
	group = MenuItemGroup(items, sort_items=False)
	group.set_selected_by_value(preset)

	result = SelectMenu[Repository](
		group,
		alignment=Alignment.CENTER,
		frame=FrameProperties.min('Additional repositories'),
		allow_reset=True,
		allow_skip=True,
		multi=True,
	).run()

	match result.type_:
		case ResultType.Skip:
			return preset
		case ResultType.Reset:
			return []
		case ResultType.Selection:
			return result.get_values()


def select_pacman_options(preset: list[str]) -> list[str]:
	# Select misc pacman.conf options like Color, ILoveCandy, etc.
	items = [MenuItem(opt, value=opt) for opt in PACMAN_OPTIONS]
	group = MenuItemGroup(items, sort_items=False)
	group.set_selected_by_value(preset)

	result = SelectMenu[str](
		group,
		alignment=Alignment.CENTER,
		frame=FrameProperties.min('Pacman options'),
		allow_reset=True,
		allow_skip=True,
		multi=True,
	).run()

	match result.type_:
		case ResultType.Skip:
			return preset
		case ResultType.Reset:
			return []
		case ResultType.Selection:
			return result.get_values()


def set_parallel_downloads(preset: int | None = None) -> int | None:
	max_recommended = 10

	header = f'Enter the number of parallel downloads (1-{max_recommended})'

	def validator(s: str | None) -> str | None:
		if s is not None:
			with contextlib.suppress(Exception):
				value = int(s)
				if 1 <= value <= max_recommended:
					return None

		return f'Value must be between 1 and {max_recommended}'

	result = EditMenu(
		'Number downloads',
		header=header,
		allow_skip=True,
		allow_reset=True,
		validator=validator,
		default_text=str(preset) if preset is not None else None,
	).input()

	match result.type_:
		case ResultType.Skip:
			return preset
		case ResultType.Reset:
			return 5
		case ResultType.Selection:
			# written by PacmanConfig.apply
			return int(result.text())
		case _:
			assert_never(result.type_)
