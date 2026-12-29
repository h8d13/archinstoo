from archinstoo.lib.args import ArchConfig
from archinstoo.lib.global_menu import GlobalMenu

MISSING = 'Timezone (in General)'


def test_install_asks_for_the_timezone() -> None:
	config = ArchConfig()
	menu = GlobalMenu(config)
	assert MISSING in menu._missing_configs()

	# what the sub-menu writes, it edits the config itself
	config.timezone = 'Europe/Paris'
	assert MISSING not in menu._missing_configs()


def test_modes_that_hide_general_need_no_timezone() -> None:
	menu = GlobalMenu(ArchConfig(), skip_boot=True, skip_auth=True)
	menu.disable_all()
	assert MISSING not in menu._missing_configs()


def test_zram_is_on_without_opening_system() -> None:
	config = ArchConfig()
	GlobalMenu(config)
	assert config.swap
	assert config.swap.zram
