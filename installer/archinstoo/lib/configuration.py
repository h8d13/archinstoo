import json
import stat
from typing import TYPE_CHECKING

from archinstoo.lib.tui.curses_menu import SelectMenu, Tui
from archinstoo.lib.tui.menu_item import MenuItem, MenuItemGroup
from archinstoo.lib.tui.prompts import prompt_choice
from archinstoo.lib.tui.types import (
	Alignment,
	FrameProperties,
	Orientation,
	PreviewStyle,
)

from .args import ArchConfig, get_arch_config_handler
from .output import debug, error, info, logger, restore_perms, warn
from .serialize import JSON

if TYPE_CHECKING:
	from collections.abc import Callable
	from pathlib import Path

	from .args import ArchConfigHandler, ArchConfigSerialization
	from .cli import Arguments


class ConfigStore:
	_USER_CONFIG_FILENAME = 'user_configuration.json'

	def __init__(self, config: ArchConfig) -> None:
		# Consolidated into one file
		#
		# :param config: Archinstoo configuration object
		# :type config: ArchConfig
		self._config = config

	@classmethod
	def _saved_config_path(cls) -> Path:
		return logger.directory / cls._USER_CONFIG_FILENAME

	def user_config_to_json(self) -> str:
		# stamp what is running, not what a loaded config claimed: the label
		# is how a replay knows which script produced the file, and every
		# script saves through here
		self._config.script = get_arch_config_handler().get_script()

		out = self._config.safe_json()
		# Note remove the sort so that we keep "menu order"
		return json.dumps(out, indent=4, cls=JSON)

	def write_debug(self) -> None:
		debug(' -- Chosen configuration --')
		debug(self.user_config_to_json())

	def confirm_config(self) -> bool:
		header = 'The specified configuration will be applied. '
		header += 'Would you like to continue?\n'

		with Tui():
			group = MenuItemGroup.yes_no()
			group.focus_item = MenuItem.yes()
			group.set_preview_for_all(lambda x: self.user_config_to_json())

			result = SelectMenu[bool](
				group,
				header=header,
				alignment=Alignment.CENTER,
				columns=2,
				orientation=Orientation.HORIZONTAL,
				allow_skip=False,
				preview_size='auto',
				preview_style=PreviewStyle.BOTTOM,
				preview_frame=FrameProperties.max('Configuration'),
			).run()

			return result.item() == MenuItem.yes()

	def _save_file(self, path: Path, content: str) -> None:
		path.write_text(content)
		path.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP)
		restore_perms(path.parent, recursive=True)
		info(f'Saved {path}')

	def save(self) -> bool:
		try:
			config_file = self._saved_config_path()
			config_file.parent.mkdir(exist_ok=True, parents=True)
			self._save_file(config_file, self.user_config_to_json())
			return True
		except Exception as e:
			warn(f'Failed to save config: {e}')
			return False

	@classmethod
	def has_saved_config(cls) -> bool:
		return cls._saved_config_path().exists()

	@classmethod
	def load_saved_config(cls) -> ArchConfigSerialization | None:
		config_file = cls._saved_config_path()
		try:
			if config_file.exists():
				with config_file.open() as f:
					data = json.load(f)
				# typed before the check below narrows the raw value
				config: ArchConfigSerialization = data

				# Validate at the boundary: valid JSON of the wrong type
				# (list/scalar/null, or dict with non-str keys) must
				# fail here, not mid-install downstream.
				if not isinstance(data, dict) or not all(
					isinstance(k, str) for k in data
				):
					warn(
						'Ignoring saved config: expected a '
						'JSON object with string keys, got '
						f'{type(data).__name__}'
					)
					return None

				return config
		except Exception as e:
			warn(f'Failed to load saved config: {e}')
		return None

	@classmethod
	def delete_saved_config(cls) -> None:
		config_file = cls._saved_config_path()
		if config_file.exists():
			config_file.unlink()
			debug(f'Deleted saved configuration {config_file}')

	@classmethod
	def prompt_resume(cls) -> ArchConfigSerialization | None:
		# Prompt user to resume from saved config. Returns config dict or None.
		if not cls.has_saved_config():
			return None

		with Tui():
			items = [
				MenuItem(text='resume from saved', value='resume'),
				MenuItem(text='start fresh', value='fresh'),
			]
			choice: str = prompt_choice(
				items,
				header='Saved configuration found:\n',
				allow_skip=False,
			)

			if choice == 'resume':
				return cls.load_saved_config()
			cls.delete_saved_config()

		return None


def require_disk_config(config: ArchConfig) -> None:
	# validate_silent for the disk scripts
	if not config.disk_config:
		error('--silent needs disk_config in the config, no disk to work on')
		raise SystemExit(1)


# Shared config resolution for the entry scripts.
# Silent: the config file is the whole input, fail loud instead of hanging on
# a menu nobody is watching. Interactive: offer resume of the saved config
# (skipped when --config was given), then loop menu -> save -> confirm.
def resolve_config(
	handler: ArchConfigHandler,
	show_menu: Callable[[ArchConfig, Arguments], None],
	validate_silent: Callable[[ArchConfig], None] | None = None,
) -> ArchConfig:
	args = handler.args

	if args.silent:
		if not args.config and not args.config_url:
			error('--silent needs --config or --config-url')
			raise SystemExit(1)

		config = handler.config
		if validate_silent:
			validate_silent(config)

		store = ConfigStore(config)
		store.write_debug()
		store.save()

		if args.dry_run:
			raise SystemExit(0)
		return config

	if not args.config and (cached := ConfigStore.prompt_resume()):
		try:
			handler.config = ArchConfig.from_config(cached)
			info('Saved selections loaded successfully')
		except Exception as e:
			debug(f'Failed to load saved selections: {e}')

	while True:
		show_menu(handler.config, args)

		config = handler.config

		store = ConfigStore(config)
		store.write_debug()
		store.save()

		if args.dry_run:
			raise SystemExit(0)
			# just save config => no error

		with Tui():
			if store.confirm_config():
				return config
			debug('Configuration aborted')
