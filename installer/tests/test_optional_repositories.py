from typing import TYPE_CHECKING

import pytest

from archinstoo.lib import hardware
from archinstoo.lib.models.packages import Repository
from archinstoo.lib.pm import config as pm_config
from archinstoo.lib.pm.config import PacmanConfig
from archinstoo.lib.pm.pacman_menu import optional_repositories
from archinstoo.lib.utils.paths import LPath

if TYPE_CHECKING:
	from pathlib import Path


@pytest.mark.parametrize(('arch', 'multilib'), [('x86_64', True), ('aarch64', False)])
def test_multilib_only_offered_on_x86_64(
	monkeypatch: pytest.MonkeyPatch, arch: str, multilib: bool
) -> None:
	monkeypatch.setattr(hardware.SysInfo, 'arch', staticmethod(lambda: arch))

	offered = set(optional_repositories())
	assert (
		{Repository.Multilib, Repository.MultilibTesting} <= offered
	) is multilib
	assert {Repository.CoreTesting, Repository.ExtraTesting} <= offered


def test_forge_is_not_a_custom_repo(
	monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
	# the Arch Ports ISO conf: forge sits next to core/extra as a port repo,
	# only the ISO builder's own repo is custom
	conf = tmp_path / 'pacman.conf'
	conf.write_text(
		"""[options]
SigLevel = Required DatabaseOptional

[ironrobin-aarch64]
Server = https://codeberg.org/ironrobin/aarch64/releases/download/packages

[forge]
Server = https://arch-linux-repo.drzee.net/arch/$repo/os/$arch

[core]
Server = https://arch-linux-repo.drzee.net/arch/$repo/os/$arch
"""
	)
	monkeypatch.setattr(pm_config, 'PACMAN_CONF', LPath(conf))

	assert [r.name for r in PacmanConfig.get_existing_custom_repos()] == [
		'ironrobin-aarch64'
	]
