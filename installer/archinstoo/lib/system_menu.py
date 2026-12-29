import textwrap
from typing import TYPE_CHECKING, override

from archinstoo.lib.args import ArchConfig
from archinstoo.lib.bootloader.bootloader_menu import BootloaderMenu
from archinstoo.lib.interactions.system_conf import select_firmware
from archinstoo.lib.kernel.selectors import select_kernel, select_swap, select_sysctl
from archinstoo.lib.menu.abstract_menu import AbstractSubMenu
from archinstoo.lib.models.bootloader import BootloaderConfiguration
from archinstoo.lib.tui.menu_item import MenuItem, MenuItemGroup
from archinstoo.lib.tui.prompts import prompt_yes_no

if TYPE_CHECKING:
	from archinstoo.lib.models.firmware import FirmwareConfiguration
	from archinstoo.lib.models.sysctl import SysctlConfiguration


class SystemMenu(AbstractSubMenu[ArchConfig]):
	# the entries are ArchConfig fields, so that is the config it edits
	def __init__(
		self, arch_config: ArchConfig, uefi: bool, skip_boot: bool = False
	) -> None:
		self._arch_config = arch_config
		self._uefi = uefi
		self._skip_boot = skip_boot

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
				text='Kernel',
				action=self._select_kernel,
				preview_action=self._prev_kernel,
				key='kernels',
			),
			MenuItem(
				text='Kernel headers',
				action=select_kernel_headers,
				preview_action=self._prev_headers,
				dependencies=['kernels'],
				key='kernel_headers',
			),
			MenuItem(
				text='Bootloader',
				action=self._select_bootloader_config,
				preview_action=self._prev_bootloader_config,
				key='bootloader_config',
			),
			MenuItem(
				text='Additional firmware',
				action=select_firmware,
				preview_action=self._prev_firmware,
				key='firmware',
			),
			MenuItem(
				text='Swap',
				action=select_swap,
				preview_action=self._prev_swap,
				key='swap',
			),
			MenuItem(
				text='Sysctl',
				action=select_sysctl,
				preview_action=self._prev_sysctl,
				key='sysctl',
			),
		]

	def _select_kernel(self, preset: list[str]) -> list[str]:
		kernels = select_kernel(preset)
		if not kernels:
			self._item_group.find_by_key('kernel_headers').value = False
		return kernels

	def _select_bootloader_config(
		self, preset: BootloaderConfiguration | None = None
	) -> BootloaderConfiguration:
		if preset is None:
			preset = BootloaderConfiguration.get_default(
				self._uefi, self._skip_boot
			)

		return BootloaderMenu(preset, self._uefi, self._skip_boot).run()

	def _prev_kernel(self, item: MenuItem) -> str | None:
		return f'Kernels: {", ".join(item.value)}' if item.value else None

	def _prev_headers(self, item: MenuItem) -> str:
		return f'Headers: {"Enabled" if item.value else "Disabled"}'

	def _prev_bootloader_config(self, item: MenuItem) -> str | None:
		config: BootloaderConfiguration | None = item.value
		return config.preview(self._uefi) if config else None

	def _prev_firmware(self, item: MenuItem) -> str | None:
		config: FirmwareConfiguration | None = item.value
		if not config:
			return None
		output = f'Firmware: {config.firmware_type.value}'
		if config.vendors:
			output += '\n' + ', '.join(v.value for v in config.vendors)
		return output

	def _prev_swap(self, item: MenuItem) -> str | None:
		if item.value is not None:
			output = (
				'Swap on zram: '
				f'{"Enabled" if item.value.zram else "Disabled"}'
			)
			if item.value.zram:
				output += (
					'\nCompression algorithm: '
					f'{item.value.algorithm.value}'
				)
				if item.value.recomp_algorithm:
					output += (
						'\nRecompression algorithm: '
						f'{item.value.recomp_algorithm.value}'
					)
			output += (
				'\nHibernation: '
				f'{"Enabled" if item.value.hibernation else "Disabled"}'
			)
			if item.value.hibernation:
				size = (
					f'{item.value.size_gib}GiB'
					if item.value.size_gib
					else 'RAM size'
				)
				output += f'\nSwap file size: {size}'
			return output
		return None

	def _prev_sysctl(self, item: MenuItem) -> str | None:
		config: SysctlConfiguration | None = item.value
		if config and config.enabled:
			output = (
				'Optimized defaults: '
				f'{"Enabled" if config.optimized else "Disabled"}\n'
			)
			entries = config.entries
			output += f'Custom entries: {len(entries)}\n'
			for line in entries[:5]:
				display = line[:60] + '...' if len(line) > 60 else line
				output += f'  {display}\n'
			if len(entries) > 5:
				output += f'  ... +{len(entries) - 5} more'
			return output
		return None


def select_kernel_headers(preset: bool) -> bool:
	header = textwrap.dedent("""\
		Install kernel headers?

		Useful for building out-of-tree drivers or DKMS modules,
		especially for non-standard kernel variants.
	""")
	choice = prompt_yes_no(header, preset)
	return preset if choice is None else choice
