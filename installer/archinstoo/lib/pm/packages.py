import subprocess
from dataclasses import fields
from functools import lru_cache
from typing import TYPE_CHECKING

from archinstoo.lib.models.packages import AvailablePackage
from archinstoo.lib.output import debug
from archinstoo.lib.pm.pacman import PACMAN_CONF, PACMAN_DB, Pacman, live, workdir

if TYPE_CHECKING:
	from archinstoo.lib.command import SysCommand


def _sync_db(args: str) -> SysCommand:
	# the run's sync db: on an Arch host -Sy must not refresh the host's
	return Pacman.run(f'--dbpath {live(PACMAN_DB)} {args}')


def _create_package_stub(repo: str, name: str, version: str) -> AvailablePackage:
	defaults = {f.name: '' for f in fields(AvailablePackage)}
	defaults.update({'repository': repo, 'name': name, 'version': version})
	return AvailablePackage(**defaults)


def _update_package(pkg: AvailablePackage, detailed: AvailablePackage) -> None:
	for f in fields(AvailablePackage):
		setattr(pkg, f.name, getattr(detailed, f.name))


def enrich_package_info(
	pkg: AvailablePackage, prefetch: list[AvailablePackage] | None = None
) -> None:
	if prefetch is None:
		prefetch = []

	# Collect packages that need enrichment
	to_enrich = []
	if not pkg.description:
		to_enrich.append(pkg)

	to_enrich.extend(p for p in prefetch if not p.description)

	if not to_enrich:
		return

	# Batch fetch with single pacman call
	try:
		pkg_names = ' '.join(p.name for p in to_enrich)
		current_package = []

		for line in _sync_db(f'-Si {pkg_names}'):
			dec_line = line.decode().rstrip()
			current_package.append(dec_line)

			if dec_line.startswith('Validated') and current_package:
				detailed = _parse_package_output(current_package)
				# Find matching package and update it
				for p in to_enrich:
					if p.name == detailed.name:
						_update_package(p, detailed)
						break
				current_package = []
	except Exception as e:
		debug(f'Failed to enrich package info: {e}')


@lru_cache
def list_available_packages() -> dict[str, AvailablePackage]:
	# Every repo section in the live pacman.conf, no explicit list: the conf is
	# already the truth pacstrap installs from (PacmanConfig.apply() writes it
	# before this menu opens), so a host's own repos (cachyos, multilib, ...)
	# show up without archinstoo having to know their names.
	packages: dict[str, AvailablePackage] = {}

	try:
		_sync_db('-Sy')
	except Exception as e:
		debug(f'Failed to sync Arch Linux package database: {e}')

	try:
		# -Sl walks repos in conf order, so setdefault (not
		# assignment) keeps the same winner pacman would pick when a
		# name exists in more than one repo
		for line in _sync_db('-Sl'):
			parts = line.decode().strip().split()
			if len(parts) >= 3:
				packages.setdefault(
					parts[1],
					_create_package_stub(
						parts[0], parts[1], parts[2]
					),
				)
	except Exception as e:
		debug(f'Failed to list available packages: {e}')

	return packages


def missing_packages(names: list[str]) -> list[str]:
	# names the synced repos lack. No listing at all (offline, failed sync)
	# checks nothing: pacstrap still reports a bad name, as without the menu
	available = list_available_packages()
	if not available:
		debug('No package listing, skipping the repository check')
		return []
	return [n for n in names if n not in available]


@lru_cache(maxsize=128)
def _normalize_key_name(key: str) -> str:
	return key.strip().lower().replace(' ', '_')


def _parse_package_output(package_meta: list[str]) -> AvailablePackage:
	package: dict[str, str] = {}
	valid_fields = {f.name for f in fields(AvailablePackage)}
	current_key: str | None = None

	for line in package_meta:
		# indented lines continue the previous field's value (wrapped
		# descriptions and multi-entry fields like Optional Deps)
		if line and line[0] in ' \t':
			if current_key:
				package[current_key] += ' ' + line.strip()
			continue

		if ':' in line:
			key, value = line.split(':', 1)
			key = _normalize_key_name(key)
			if key in valid_fields:
				package[key] = value.strip()
				current_key = key
			else:
				current_key = None

	return AvailablePackage(**package)


def with_dependencies(names: set[str], last: list[str]) -> set[str]:
	# all a fresh target gets for these names: pacman's own answer, against an
	# empty local db. Nothing when one of them is in no synced repo.
	# last: installed after the rest, whose packages may provide what they need
	root = workdir() / 'fresh'
	(root / 'local').mkdir(parents=True, exist_ok=True)
	if not (sync := root / 'sync').is_symlink():
		sync.symlink_to(live(PACMAN_DB) / 'sync')

	proc = subprocess.run(  # noqa: S603 - fixed argv, names from the config
		[
			*('pacman', '-Sp', '--noconfirm', '--print-format', '%n'),
			*('--config', str(live(PACMAN_CONF)), '--dbpath', str(root)),
			*sorted(names, key=lambda name: (name in last, name)),
		],
		capture_output=True,
		text=True,
		check=False,
	)
	if proc.returncode != 0:
		debug(f'Could not resolve the package set: {proc.stderr.strip()}')
		return set()
	return set(proc.stdout.split())
