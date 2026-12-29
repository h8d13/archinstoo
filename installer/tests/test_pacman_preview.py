from archinstoo.lib.args import ArchConfig
from archinstoo.lib.global_menu import GlobalMenu
from archinstoo.lib.models.mirrors import (
	CustomServer,
	MirrorRegion,
	PacmanConfiguration,
)
from archinstoo.lib.models.packages import Repository


def test_every_pacman_setting_is_previewed() -> None:
	menu = GlobalMenu(ArchConfig())
	item = menu._item_group.find_by_key('pacman_config')
	item.value = PacmanConfiguration(
		mirror_regions=[
			MirrorRegion('Germany', []),
			MirrorRegion('France', []),
		],
		custom_servers=[CustomServer('https://example.org/$repo')],
		optional_repositories=[Repository.Multilib],
		pacman_options=['Color', 'ILoveCandy'],
		parallel_downloads=8,
	)

	assert menu._prev_pacman_config(item) == (
		'Mirror regions: Germany, France\n'
		'Optional repositories: multilib\n'
		'Misc options: Color, ILoveCandy\n'
		'Parallel downloads: 8\n'
		'Custom servers:\n'
		'https://example.org/$repo'
	)
