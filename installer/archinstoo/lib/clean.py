from shutil import rmtree
from typing import TYPE_CHECKING

from archinstoo.lib.output import info, logger

if TYPE_CHECKING:
	from pathlib import Path


def clean_logs() -> None:
	# --clean: wipe the log directory, sibling of clean_cache below
	for item in logger.directory.iterdir():
		# .info reuses the file type gleaned from iterdir()'s
		# scandir, no extra stat
		if item.info.is_dir():
			rmtree(item)
		else:
			item.unlink()


def clean_cache(root: Path) -> None:
	# only clean a source checkout: an installed copy has no pyproject.toml
	# beside it, and its caches belong to the package manager
	if not (root / 'pyproject.toml').is_file():
		return

	deleted = []

	info('Cleaning up...')
	try:
		for dirpath, dirnames, _ in root.walk():
			for dirname in dirnames:
				if dirname.lower() == '__pycache__':
					full_path = dirpath / dirname
					try:
						rmtree(full_path)
						deleted.append(full_path)
					except Exception as e:
						info(
							'Failed to delete '
							f'{full_path}: {e}'
						)
	except KeyboardInterrupt, PermissionError:
		pass

	if deleted:
		info(f'Done. {len(deleted)} cache folder(s) deleted.')
	else:
		info('Nothing to do.')
