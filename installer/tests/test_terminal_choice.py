# A terminal choice is a package plus TERMINAL in /etc/environment, nothing
# more: shipped WM configs keep their upstream terminal and the profile
# installs it, only our own noctalia assets launch $TERMINAL (alacritty
# when unset).

import textwrap
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from archinstoo.default_profiles.desktops.awesome import AwesomeProfile
from archinstoo.default_profiles.desktops.noctalia import NoctaliaProfile
from archinstoo.default_profiles.desktops.river import RiverProfile
from archinstoo.lib.applications.cat.terminal import TerminalApp
from archinstoo.lib.installer import Installer
from archinstoo.lib.models.applications import (
	Terminal,
	TerminalConfiguration,
)
from archinstoo.lib.models.users import User
from archinstoo.lib.sysconfig import write_environment

if TYPE_CHECKING:
	from pathlib import Path


def _session(target: Path, monkeypatch: pytest.MonkeyPatch) -> Installer:
	installation = Installer.__new__(Installer)
	installation.target = target
	monkeypatch.setattr(
		installation, 'arch_chroot', lambda cmd: None, raising=False
	)
	monkeypatch.setattr(
		installation,
		'add_additional_packages',
		lambda pkgs: None,
		raising=False,
	)
	return installation


def test_write_environment_replaces_in_place(tmp_path: Path) -> None:
	# a key the caller owns is rewritten where it stands: no duplicate line,
	# and no stale value surviving a second pass (a rerun writes it again).
	# Lines nobody claims stay as they are
	(tmp_path / 'etc').mkdir()
	(tmp_path / 'etc/environment').write_text(
		textwrap.dedent("""\
			# set by hand
			XKB_DEFAULT_LAYOUT=be
			EDITOR=nano
		""")
	)

	write_environment(tmp_path, {'TERMINAL': 'foot'})
	write_environment(
		tmp_path, {'TERMINAL': 'kitty', 'XKB_DEFAULT_LAYOUT': 'de', 'LANG': 'C'}
	)

	assert (tmp_path / 'etc/environment').read_text() == textwrap.dedent("""\
		# set by hand
		XKB_DEFAULT_LAYOUT=de
		EDITOR=nano
		TERMINAL=kitty
		LANG=C
	""")


def test_terminal_app_installs_and_exports(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	(tmp_path / 'etc').mkdir()
	installation = _session(tmp_path, monkeypatch)

	installed: list[list[str]] = []
	monkeypatch.setattr(
		installation, 'add_additional_packages', installed.append, raising=False
	)

	TerminalApp().install(
		installation, TerminalConfiguration(terminal=Terminal.KONSOLE)
	)

	assert installed == [['konsole']]
	assert (tmp_path / 'etc/environment').read_text() == 'TERMINAL=konsole\n'


def test_river_installs_classic_not_the_rewrite() -> None:
	# extra/river is the 0.4 compositor without a window manager and none is
	# packaged; river-classic is the line that runs standalone
	packages = RiverProfile().packages

	assert 'river-classic' in packages
	assert 'river' not in packages


# verbatim from xorg-xinit 1.4.4-1: what startx falls back to with no
# ~/.xinitrc. The profile installs none of it and no longer edits it
_STOCK_XINITRC = """\
xclock="xclock"
xterm="xterm"
twm="twm"

"$twm" &
"$xclock" -geometry 50x50-1+1 &
exec "$xterm" -geometry 80x66+0+0 -name login
"""


def _awesome_target(tmp_path: Path) -> Path:
	xinitrc = tmp_path / 'etc/X11/xinit/xinitrc'
	xinitrc.parent.mkdir(parents=True)
	xinitrc.write_text(_STOCK_XINITRC)

	return xinitrc


def test_awesome_starts_from_a_user_xinitrc(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	# no greeter in this profile, so startx is the way in and ~/.xinitrc wins
	# over the packaged session
	shipped = _awesome_target(tmp_path)

	AwesomeProfile().provision(
		_session(tmp_path, monkeypatch), [User('ada', None, False)]
	)

	assert (tmp_path / 'home/ada/.xinitrc').read_text() == 'exec awesome\n'
	assert shipped.read_text() == _STOCK_XINITRC, (
		'the packaged xinitrc must be left alone'
	)


@pytest.mark.parametrize(
	('compositor', 'configs'),
	[
		('niri', ['niri/config.kdl']),
		('hyprland', ['hypr/hyprland.lua']),
		('sway', ['sway/config']),
		('labwc', ['labwc/autostart', 'labwc/rc.xml']),
		('umbriel', ['umbriel/config.toml']),
	],
)
def test_noctalia_config_lands_where_the_compositor_reads_it(
	tmp_path: Path, compositor: str, configs: list[str]
) -> None:
	profile = NoctaliaProfile()
	profile.custom_settings['noctalia_compositor'] = compositor
	owned: list[tuple[str, str]] = []
	session = SimpleNamespace(
		target=tmp_path, chown_tree=lambda *args: owned.append(args)
	)

	profile.provision(session, [User('ada', None, False)])  # type: ignore[arg-type]

	home = tmp_path / 'home/ada/.config'
	written = sorted(p for p in home.rglob('*') if p.is_file())
	assert [str(p.relative_to(home)) for p in written] == configs
	text = ''.join(p.read_text() for p in written)
	assert '${TERMINAL:-alacritty}' in text
	assert owned == [('ada', '/home/ada/.config')]
