import time
import urllib.parse
from typing import TYPE_CHECKING, ClassVar

from archinstoo.lib.models.mirrors import (
	MirrorRegion,
	MirrorStatusEntryV3,
	MirrorStatusListV3,
)
from archinstoo.lib.output import debug, info, warn
from archinstoo.lib.pm.config import PacmanConfig
from archinstoo.lib.pm.pacman import MIRRORLIST, live
from archinstoo.lib.pm.speedtest import mirror_speed
from archinstoo.lib.utils.net import fetch_data_from_url

if TYPE_CHECKING:
	from pathlib import Path

	from archinstoo.lib.models.mirrors import PacmanConfiguration


class _MirrorCache:
	data: ClassVar[dict[str, list[MirrorStatusEntryV3]]] = {}
	is_remote: bool = False


class MirrorListHandler:
	def __init__(
		self,
		local_mirrorlist: Path | None = None,
	) -> None:
		self._local_mirrorlist = local_mirrorlist or live(MIRRORLIST)

	def is_loaded(self) -> bool:
		return bool(_MirrorCache.data)

	def _mappings(self) -> dict[str, list[MirrorStatusEntryV3]]:
		if not _MirrorCache.data:
			self.load_mirrors()
			if not _MirrorCache.data:
				raise RuntimeError('Failed to load mirror list')

		return _MirrorCache.data

	def get_mirror_regions(self) -> list[MirrorRegion]:
		available_mirrors = []
		mappings = self._mappings()

		for region_name, status_entry in mappings.items():
			urls = [entry.server_url for entry in status_entry]
			region = MirrorRegion(region_name, urls)
			available_mirrors.append(region)

		return available_mirrors

	def load_mirrors(self) -> None:
		if _MirrorCache.data:
			return

		_MirrorCache.is_remote = self.load_remote_mirrors()
		debug(f'load mirrors: {_MirrorCache.is_remote}')
		if not _MirrorCache.is_remote:
			self.load_local_mirrors()

	def load_remote_mirrors(self) -> bool:
		attempts = 3

		for attempt_nr in range(attempts):
			try:
				data = fetch_data_from_url(
					'https://archlinux.org/mirrors/status/json/'
				)
				_MirrorCache.data.update(
					self._parse_remote_mirror_list(data)
				)
				return True
			except Exception as e:
				debug(f'Error fetching from archlinux.org: {e}')
				time.sleep(attempt_nr + 1)

		debug(
			'Unable to fetch mirror list remotely, falling back '
			'to local mirror list'
		)
		return False

	def load_local_mirrors(self) -> None:
		with self._local_mirrorlist.open('r') as fp:
			mirrorlist = fp.read()
			parsed = self._parse_local_mirrors(mirrorlist)
			_MirrorCache.data.update(parsed)

		count = sum(len(v) for v in parsed.values())
		if count == 0:
			warn(f'No mirrors found in {self._local_mirrorlist}')
		else:
			debug(
				f'Loaded {count} mirrors in {len(parsed)} '
				f'regions from {self._local_mirrorlist}'
			)

	def regions_config(self, regions: list[MirrorRegion], speed_sort: bool) -> str:
		config = ''

		for region in regions:
			sorted_stati = self.get_status_by_region(
				region.name, speed_sort=speed_sort
			)

			config += f'\n\n## {region.name}\n'

			for status in sorted_stati:
				config += f'Server = {status.server_url}\n'

		return config

	def get_status_by_region(
		self, region: str, speed_sort: bool
	) -> list[MirrorStatusEntryV3]:
		mappings = self._mappings()
		region_list = mappings[region]

		# Only sort if we have remote mirror data with score/speed info
		# Local mirrors lack this data and can be modified manually before-hand
		# Or reflector potentially ran already
		if _MirrorCache.is_remote and speed_sort:
			# simple counter to show progress
			total = len(region_list)
			for i, mirror in enumerate(region_list, 1):
				# measured once and kept on the entry, this tick runs it
				mirror_speed(mirror)
				print(
					f'\rTesting mirror speeds {i}/{total}',
					end='',
					flush=True,
				)
			print()

			# Sort by speed descending (higher is better in bitrate
			# form core.db download)
			return sorted(
				region_list, key=lambda mirror: -mirror_speed(mirror)
			)
		# just return as-is without sorting?
		return region_list

	def _parse_remote_mirror_list(
		self, mirrorlist: str
	) -> dict[str, list[MirrorStatusEntryV3]]:
		mirror_status = MirrorStatusListV3.from_json(mirrorlist)

		sorting_placeholder: dict[str, list[MirrorStatusEntryV3]] = {}

		for mirror in mirror_status.urls:
			# We filter out mirrors that have bad criteria values: disabled
			# by mirror-list admins, not synced recently, or a bad
			# mirror.score (error rate over time, reported from backend):
			# https://github.com/archlinux/archweb/blob/31333d3516c91db9a2f2d12260bd61656c011fd1/mirrors/utils.py#L111C22-L111C66
			if (
				mirror.active is False
				or mirror.last_sync is None
				or mirror.score is None
				or mirror.score >= 100
			):
				continue

			if not mirror.country:
				# TODO: This should be removed once RFC!29 is merged and
				# completed Until then, there are mirrors which lacks
				# data in the backend and there is no way of knowing
				# where they're located. So we have to assume world-wide
				mirror.country = 'Worldwide'

			if mirror.url.startswith('http'):
				sorting_placeholder.setdefault(
					mirror.country, []
				).append(mirror)

		sorted_by_regions: dict[str, list[MirrorStatusEntryV3]] = dict(
			sorted(sorting_placeholder.items())
		)

		return sorted_by_regions

	def _parse_local_mirrors(
		self, mirrorlist: str
	) -> dict[str, list[MirrorStatusEntryV3]]:
		lines = mirrorlist.splitlines()

		mirror_list: dict[str, list[MirrorStatusEntryV3]] = {}

		current_region = ''
		has_countries = any(entry.strip().startswith('### ') for entry in lines)

		for line in map(str.strip, lines):
			# ### Country (ARM mirrorlist format)
			if line.startswith('### '):
				current_region = line.removeprefix('### ').strip()
				mirror_list.setdefault(current_region, [])
			# ## header is country on x86; on ARM it's a city
			# subheader under ###, keep current_region
			elif line.startswith('## ') and not has_countries:
				current_region = line.removeprefix('## ').strip()
				mirror_list.setdefault(current_region, [])

			# pick up both "Server = ..." and "#Server = ..."
			server_line = line.lstrip('#').strip()
			if server_line.startswith('Server = '):
				if not current_region:
					current_region = 'Local'
					mirror_list.setdefault(current_region, [])

				url = server_line.removeprefix('Server = ')
				# strip both x86 ($repo/os/$arch) and ARM
				# ($arch/$repo) suffixes
				url = url.removesuffix('$repo/os/$arch').removesuffix(
					'$arch/$repo'
				)

				mirror_entry = MirrorStatusEntryV3(
					url=url,
					protocol=urllib.parse.urlparse(url).scheme,
					active=True,
					country=current_region or 'Worldwide',
					# The following values are normally populated by
					# archlinux.org mirror-list endpoint, and can't
					# be known from just the local mirror-list file.
					country_code='WW',
					isos=True,
					ipv4=True,
					ipv6=True,
					details='Locally defined mirror',
				)

				mirror_list[current_region].append(mirror_entry)

		return mirror_list


def set_mirrors(
	target: Path,
	pacman_configuration: PacmanConfiguration,
	on_target: bool = False,
) -> None:
	# same conf and mirrorlist twice: once on the live system for pacstrap,
	# once on the target so the installed pacman starts from the same choices
	info('Setting mirrors on ' + ('target' if on_target else 'live system...'))

	mirrorlist_path = (
		target / MIRRORLIST.relative_to_root()
		if on_target
		else live(MIRRORLIST)
	)

	# repos, custom repos, misc options and ParallelDownloads all land in
	# the conf for this side of the install
	PacmanConfig.apply_config(pacman_configuration, target if on_target else None)

	# Speed test only for the live system, target reuses the same order
	regions_config = MirrorListHandler().regions_config(
		pacman_configuration.mirror_regions, speed_sort=not on_target
	)
	if regions_config:
		debug(f'Mirrorlist:\n{regions_config}')
		mirrorlist_path.write_text(regions_config)

	if custom_servers := pacman_configuration.custom_servers_config():
		debug(f'Custom servers:\n{custom_servers}')

		content = mirrorlist_path.read_text()
		mirrorlist_path.write_text(f'{custom_servers}\n\n{content}')
