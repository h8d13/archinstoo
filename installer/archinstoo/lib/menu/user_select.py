from archinstoo.lib.tui.menu_item import MenuItem
from archinstoo.lib.tui.prompts import prompt_choices


def select_users_for(
	name: str, users: list[str], preset: list[str] | None
) -> list[str] | None:
	# None is everyone, and what a single user gets without being asked
	if len(users) < 2:
		return preset

	return prompt_choices(
		[MenuItem(u, value=u) for u in users],
		users if preset is None else preset,
		header=f'Which users is {name} for?\n'
		'Its packages are installed for the whole system.\n',
		frame='Users',
	)
