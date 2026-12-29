from typing import override

from archinstoo.lib.args import ArchConfig
from archinstoo.lib.interactions.general_conf import (
	select_hostname,
	select_ntp,
	select_timezone,
)
from archinstoo.lib.localization.catalog import get_kb_layout
from archinstoo.lib.localization.locale_menu import LocaleMenu
from archinstoo.lib.menu.abstract_menu import AbstractSubMenu
from archinstoo.lib.models.localization import LocaleConfiguration
from archinstoo.lib.models.network import NetworkConfiguration, NicType
from archinstoo.lib.network.network_menu import select_network
from archinstoo.lib.output import FormattedOutput
from archinstoo.lib.tui.menu_item import MenuItem, MenuItemGroup


class GeneralMenu(AbstractSubMenu[ArchConfig]):
	# the entries are ArchConfig fields, so that is the config it edits
	def __init__(self, arch_config: ArchConfig) -> None:
		self._arch_config = arch_config

		menu_options = self._define_menu_options()
		self._item_group = MenuItemGroup(
			menu_options, sort_items=False, checkmarks=True
		)

		super().__init__(self._item_group, config=self._arch_config)

	@override
	def run(self, additional_title: str | None = None) -> ArchConfig:
		super().run(additional_title=additional_title)
		return self._arch_config

	def _define_menu_options(self) -> list[MenuItem]:
		return [
			MenuItem(
				text='Locales',
				action=self._locale_selection,
				preview_action=self._prev_locale,
				key='locale_config',
			),
			MenuItem(
				text='Hostname',
				action=select_hostname,
				preview_action=self._prev_hostname,
				key='hostname',
			),
			MenuItem(
				text='Network config',
				action=select_network,
				preview_action=self._prev_network_config,
				key='network_config',
			),
			MenuItem(
				text='Timezone',
				# not mandatory here, that would refuse Back until it is
				# set: GlobalMenu asks for it before the install
				action=select_timezone,
				preview_action=self._prev_tz,
				key='timezone',
			),
			MenuItem(
				text='Automatic time sync',
				action=select_ntp,
				preview_action=self._prev_ntp,
				key='ntp',
			),
		]

	def _locale_selection(self, preset: LocaleConfiguration) -> LocaleConfiguration:
		return LocaleMenu(preset).run()

	def _prev_locale(self, item: MenuItem) -> str:
		config: LocaleConfiguration | None = item.value
		if config is None or config.kb_layout is None:
			config = LocaleConfiguration.default(get_kb_layout())
		return config.preview()

	def _prev_hostname(self, item: MenuItem) -> str | None:
		if item.value is not None:
			return f'Hostname: {item.value}'
		return None

	def _prev_network_config(self, item: MenuItem) -> str | None:
		if item.value:
			network_config: NetworkConfiguration = item.value
			if network_config.type == NicType.MANUAL:
				output = FormattedOutput.as_table(network_config.nics)
			else:
				output = (
					'Network '
					f'configuration:\n{network_config.type.display_msg()}'
				)

			if network_config.dns:
				output += f'\nDNS: {network_config.dns.display_msg()}'

			return output
		return None

	def _prev_tz(self, item: MenuItem) -> str | None:
		if item.value:
			return f'Timezone: {item.value}'
		return None

	def _prev_ntp(self, item: MenuItem) -> str | None:
		if item.value is not None:
			output = 'NTP: '
			output += 'Enabled' if item.value else 'Disabled'
			return output
		return None
