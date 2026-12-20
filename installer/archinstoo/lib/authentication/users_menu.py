import re
from typing import override

from archinstoo.lib.menu.list_manager import ListManager
from archinstoo.lib.models.users import Shell, SupplementaryGroup, User
from archinstoo.lib.tui.curses_menu import SelectMenu
from archinstoo.lib.tui.menu_item import MenuItem, MenuItemGroup
from archinstoo.lib.tui.prompts import prompt_choice, prompt_text, prompt_yes_no
from archinstoo.lib.tui.result import ResultType
from archinstoo.lib.tui.types import Alignment, FrameProperties

from .password_prompt import get_password


class UserList(ListManager[User]):
	def __init__(self, prompt: str, lusers: list[User]) -> None:
		self._actions = [
			'Add a user',
			'Manage stash URLs',
			'Change password',
			'Change shell',
			'Manage groups',
			'Promote/Demote user',
			'Encrypt/Decrypt home',
			'Delete User',
		]

		super().__init__(
			lusers,
			[self._actions[0]],
			self._actions[1:],
			prompt,
		)

	@override
	def selected_action_display(self, selection: User) -> str:
		return selection.username

	@override
	def handle_action(
		self, action: str, entry: User | None, data: list[User]
	) -> list[User]:
		if action == self._actions[0]:  # add
			if (new_user := self._add_user()) is not None:
				# in case a user with the same username as an existing
				# user was created we'll replace the existing one
				data = [
					d
					for d in data
					if d.username != new_user.username
				]
				data += [new_user]
				self._data = data  # update before showing sub-menu
				self._run_actions_on_entry(new_user)
		elif action == self._actions[1] and entry:  # manage stash urls
			user = next(filter(lambda x: x == entry, data))
			user.stash_urls = self._manage_stash_urls(user)
		elif action == self._actions[2] and entry:  # change password
			header = f'User: {entry.username}\n'
			new_password = get_password('Password', header=header)

			if new_password:
				user = next(filter(lambda x: x == entry, data))
				user.password = new_password
		elif action == self._actions[3] and entry:  # change shell
			user = next(filter(lambda x: x == entry, data))
			user.shell = _select_shell(user.shell, elev=user.elev)
		elif action == self._actions[4] and entry:  # manage groups
			user = next(filter(lambda x: x == entry, data))
			user.groups = _select_groups(user.groups)
		elif action == self._actions[5] and entry:  # promote/demote
			user = next(filter(lambda x: x == entry, data))
			user.elev = not user.elev
		elif action == self._actions[6] and entry:  # home encryption
			user = next(filter(lambda x: x == entry, data))
			# homed derives the key from the password, a hash cannot
			user.home_enc = not user.home_enc and bool(user.plaintext)
		elif action == self._actions[7] and entry:  # delete
			data = [d for d in data if d != entry]

		return data

	def _check_for_correct_username(self, username: str | None) -> str | None:
		if (
			username is not None
			and re.match(r'^[a-z_][a-z0-9_-]*\$?$', username)
			and len(username) <= 32
		):
			return None
		return 'The username you entered is invalid'

	def _validate_stash_url(self, url: str | None) -> str | None:
		if not url:
			return None
		# Strip optional #branch suffix, validate git URL
		if re.match(r'^(https?://|git@|git://)', url.partition('#')[0]):
			return None
		return 'Invalid git URL'

	def _manage_stash_urls(self, user: User) -> list[str]:
		urls = list(user.stash_urls)

		items = [MenuItem(url, url) for url in urls]
		items.append(MenuItem('Add new stash URL', '__add__'))

		header = f'User: {user.username}\n'
		header += (
			'Select URL to remove, or add new\n'
			if urls
			else 'No stash URLs configured\n'
		)

		group = MenuItemGroup(items)
		result = SelectMenu[str](
			group,
			header=header,
			allow_skip=True,
			alignment=Alignment.CENTER,
		).run()

		match result.type_:
			case ResultType.Skip:
				return urls
			case ResultType.Selection:
				selected = str(result.item().value)
				if selected == '__add__':
					if new_url := self._get_stash_url():
						urls.append(new_url)
				else:
					urls.remove(selected)
			case _:
				pass

		return urls

	def _get_stash_url(self) -> str | None:
		header = (
			'Format: https://provider.com/user/repo#branch\nBranch is '
			'optional\n'
		)
		return (
			prompt_text(
				'Stash URL', header, validator=self._validate_stash_url
			)
			or None
		)

	def _add_user(self) -> User | None:
		username = prompt_text(
			'Username', validator=self._check_for_correct_username
		)
		if not username:
			return None

		header = f'Username: {username}\n'

		password = get_password('Password', header=header, allow_skip=True)

		if not password:
			return None

		header += f'Password: {password.hidden()}\n\n'
		header += f'Should "{username}" be a superuser?\n'

		elev = prompt_yes_no(header, preset=True, allow_skip=False)
		shell = _select_shell(elev=elev)

		return User(username, password, elev, shell=shell)


def _select_shell(preset: Shell = Shell.BASH, elev: bool = False) -> Shell:
	choices = [s for s in Shell if s != Shell.RBASH or not elev]
	items = [MenuItem(s.value, value=s) for s in choices]
	return prompt_choice(items, preset, frame='Shell') or preset


def _select_groups(preset: list[str] | None = None) -> list[str]:
	group = MenuItemGroup.from_enum(SupplementaryGroup)

	if preset:
		group.set_selected_by_value(
			[
				SupplementaryGroup(g)
				for g in preset
				if g in SupplementaryGroup
			]
		)

	result = SelectMenu[SupplementaryGroup](
		group,
		allow_skip=True,
		alignment=Alignment.CENTER,
		frame=FrameProperties.min('Groups'),
		multi=True,
	).run()

	match result.type_:
		case ResultType.Selection:
			return [g.value for g in result.get_values()]
		case ResultType.Skip:
			return preset or []
		case _:
			return preset or []


def select_users(
	prompt: str = '', defined_users: list[User] | None = None
) -> list[User]:
	if defined_users is None:
		defined_users = []

	return UserList(prompt, defined_users).run()
