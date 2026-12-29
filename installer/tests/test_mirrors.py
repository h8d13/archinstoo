# From the archlinux.org status feed to the mirrorlist pacman reads, on the
# live system for pacstrap and then on the target.

import io
import json
import urllib.request
from types import SimpleNamespace
from typing import TYPE_CHECKING

from archinstoo.lib.models.mirrors import (
	CustomServer,
	MirrorRegion,
	PacmanConfiguration,
)
from archinstoo.lib.pm import config as pm_config
from archinstoo.lib.pm import mirrors

if TYPE_CHECKING:
	from pathlib import Path

	import pytest


def _entry(name: str, **changed: object) -> dict[str, object]:
	return {
		'url': f'https://{name}.example.org/',
		'protocol': 'https',
		'active': True,
		'country': 'Germany',
		'country_code': 'DE',
		'isos': True,
		'ipv4': True,
		'ipv6': False,
		'details': '',
		'last_sync': '2026-06-08T09:30:00Z',
		'score': 1.7,
		**changed,
	}


# archlinux.org/mirrors/status/json/, version 3
STATUS = json.dumps(
	{
		'cutoff': 86400,
		'last_check': '2026-06-08T10:00:00Z',
		'num_checks': 1,
		'version': 3,
		'urls': [
			_entry('slow'),
			_entry('fast'),
			_entry('inactive', active=False),
			_entry('unsynced', last_sync=None),
			_entry('unscored', score=None),
			_entry('failing', score=100),
			_entry('rsync', url='rsync://rsync.example.org/'),
			_entry('nowhere', country=''),
		],
	}
)
FAST_FIRST = """\


## Germany
Server = https://fast.example.org/$repo/os/$arch
Server = https://slow.example.org/$repo/os/$arch
"""


def test_mirrorlist_from_the_status_feed(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	live = tmp_path / 'live'
	target = tmp_path / 'target'
	for etc in (live, target / 'etc'):
		etc.mkdir(parents=True)
		(etc / 'pacman.conf').write_text('[options]\n[core]\n')
	(target / 'etc/pacman.d').mkdir()
	for module in (pm_config, mirrors):
		monkeypatch.setattr(module, 'live', lambda path: live / path.name)
	monkeypatch.setattr(mirrors._MirrorCache, 'data', {})
	monkeypatch.setattr(mirrors._MirrorCache, 'is_remote', False)
	monkeypatch.setattr(mirrors, 'fetch_data_from_url', lambda _: STATUS)
	fetched: list[str] = []

	def core_db(req: urllib.request.Request, *_: object) -> io.BytesIO:
		fetched.append(req.full_url)
		return io.BytesIO(b'x' * (10**7 if 'fast' in req.full_url else 1))

	monkeypatch.setattr(urllib.request, 'urlopen', core_db)

	regions = mirrors.MirrorListHandler().get_mirror_regions()
	assert [(r.name, len(r.urls)) for r in regions] == [
		('Germany', 2),
		('Worldwide', 1),
	]

	config = PacmanConfiguration(
		mirror_regions=[MirrorRegion('Germany', [])],
		custom_servers=[CustomServer('https://lan/$repo')],
	)
	installation = SimpleNamespace(target=target)
	mirrors.set_mirrors(installation, config)  # type: ignore[arg-type]

	custom = '## Custom Servers\nServer = https://lan/$repo\n\n'
	assert (live / 'mirrorlist').read_text() == custom + FAST_FIRST
	# measured once: listing the region again fetches no core.db
	assert len(fetched) == 2
	mirrors.MirrorListHandler().regions_config(
		config.mirror_regions, speed_sort=True
	)
	assert len(fetched) == 2

	mirrors.set_mirrors(installation, config, on_target=True)  # type: ignore[arg-type]
	mirrorlist = (target / 'etc/pacman.d/mirrorlist').read_text()
	assert mirrorlist.startswith(custom)
	assert 'https://fast.example.org/' in mirrorlist
