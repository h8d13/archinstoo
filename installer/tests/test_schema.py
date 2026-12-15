# Drift guard for schema.toml (generated, see lib/schema_gen.py):
#   - the committed file is what the generator produces right now
#   - every package literal anywhere in the package is claimed by some section
#   - every option set the installer offers has a section covering it
#   - every app_config category has a section with a pick, and the pick path
#     is real
#   - _resolve reads every section, and NVGEN still tracks what it yields

import ast
import importlib.machinery
import re
import tomllib
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, get_type_hints
from unittest.mock import MagicMock

import pytest

from archinstoo.lib import installer, schema, schema_gen
from archinstoo.lib.args import ArchConfig
from archinstoo.lib.hardware import SysInfo
from archinstoo.lib.models.applications import (
	ApplicationConfiguration,
	ApplicationSerialization,
	Audio,
	Firewall,
	PowerManagement,
	Security,
)
from archinstoo.lib.models.authentication import (
	AuthenticationConfiguration,
	PrivilegeEscalation,
)
from archinstoo.lib.models.firmware import (
	FULL_FIRMWARE,
	FirmwareType,
	FirmwareVendor,
)
from archinstoo.lib.models.graphics import GfxPackage
from archinstoo.lib.models.kernel import Kernel
from archinstoo.lib.models.profile import SeatAccess
from archinstoo.lib.models.swap import SwapConfigSerialization, SwapConfiguration
from archinstoo.lib.pm import aur, groups
from archinstoo.lib.profile.profiles_handler import ProfileHandler
from archinstoo.lib.schema import SCHEMA, SCHEMA_PATH
from archinstoo.scripts import _resolve

if TYPE_CHECKING:
	from enum import Enum


def test_committed_schema_is_current() -> None:
	# the one check the generated file exists for: everything below only
	# matters because this can be regenerated and diffed
	assert SCHEMA_PATH.read_text() == schema_gen.render(), (
		f'{SCHEMA_PATH.name} is stale, run `python -m archinstoo '
		'--script schema`'
	)


def test_every_section_is_a_table() -> None:
	# a top-level `key = [...]` written after the first [header] silently nests
	# under it, which is why the generator emits tables only
	for key, section in SCHEMA.items():
		assert isinstance(section, dict), f'schema[{key!r}] is not a table'


# -- option sets -------------------------------------------------------------
#
# Most sections are built by iterating an enum, so their keys match by
# construction and need no test. These are the ones the generator spells out
# member by member, where a new option can be forgotten.

_EXACT_SECTIONS: dict[str, type[Enum]] = {
	'firmware': FirmwareType,
	'audio': Audio,
	'firewalls': Firewall,
	'power_management': PowerManagement,
	'security': Security,
}


@pytest.mark.parametrize(
	('key', 'enum'), _EXACT_SECTIONS.items(), ids=list(_EXACT_SECTIONS)
)
def test_exact_sections(key: str, enum: type[Enum]) -> None:
	schema_keys = set(SCHEMA[key])
	enum_values = {e.value for e in enum}
	assert schema_keys == enum_values, (
		f'schema[{key!r}] options drifted from {enum.__name__}: '
		f'schema-only={sorted(schema_keys - enum_values)} '
		f'code-only={sorted(enum_values - schema_keys)}'
	)


# -- app_config picks --------------------------------------------------------
#
# The literal test below cannot see an enum-driven category (its packages are
# runtime values), so a category with no section would pass everything and be
# invisible to count and nvchecker. The pick is what ties app_config to
# the section that answers it.

_PICKED = [s for s in schema_gen.SECTIONS if s.pick]


def test_every_app_category_has_a_pick() -> None:
	picked = {s.pick[0] for s in _PICKED}
	categories = set(ApplicationConfiguration._config_parsers())
	assert picked == categories, (
		f'categories with no pick: {sorted(categories - picked)}; '
		f'picks with no category: {sorted(picked - categories)}'
	)


def _walk(serialization: type, path: tuple[str, ...]) -> None:
	# NotRequired is stripped by get_type_hints, leaving the nested TypedDict
	hints = get_type_hints(serialization)
	assert path[0] in hints, (
		f'{path[0]!r} is not a field of {serialization.__name__}'
	)
	if len(path) > 1:
		_walk(hints[path[0]], path[1:])


@pytest.mark.parametrize('section', _PICKED, ids=[s.key for s in _PICKED])
def test_pick_paths_exist_in_the_serialization(section: schema_gen.Section) -> None:
	# a typo in a pick would walk past the field and resolve to nothing forever
	_walk(ApplicationSerialization, section.pick)


def test_resolve_walks_the_picks() -> None:
	# one of each shape: flag on a flat section, name on a flat section, name
	# on a table, list on a table; an unknown name drops out
	app: ApplicationSerialization = {
		'media_codecs_config': {'enabled': True},
		'print_service_config': {'enabled': False},
		'cpu_scheduler_config': {'scheduler': 'scx_lavd'},
		'monitor_config': {'monitor': 'htop'},
		'management_config': {'tools': ['git', 'not-a-tool']},
	}

	expected = (
		set(SCHEMA['media_codecs']['packages'])
		| set(SCHEMA['cpu_scheduler']['packages'])
		| {'htop', 'git'}
	)
	assert _resolve._application_packages(app) == expected


@pytest.mark.parametrize(
	'swap',
	[None, {}, {'hibernation': True}, {'zram': False}, {'zram': True}],
)
def test_resolve_agrees_with_the_install_on_zram(
	swap: SwapConfigSerialization | None,
) -> None:
	# count once read a section without the key as zram off
	installed = swap is not None and SwapConfiguration.parse_arg(swap).zram
	listed = 'zram-generator' in _resolve.collect({'swap': swap})
	assert listed == installed


@pytest.mark.parametrize('kernels', [None, [], ['linux-zen']])
def test_resolve_agrees_with_the_install_on_kernels(kernels: list[str] | None) -> None:
	# from_config keeps the default for an empty list, count listed no kernel
	raw: Any = {'kernels': kernels, 'kernel_headers': True}
	installed = ArchConfig.from_config(raw).kernels
	expected = {*installed, *(f'{k}-headers' for k in installed)}
	# both ways: no kernel the install leaves out either
	listed = _resolve.collect(raw) - _resolve.collect({'kernels': ['none']})
	assert listed - {'none'} == expected


@pytest.mark.parametrize('is_vm', [True, False])
def test_resolve_agrees_with_the_install_on_unset_firmware(
	monkeypatch: pytest.MonkeyPatch, is_vm: bool
) -> None:
	# an unset section is MINIMAL on a VM, count listed linux-firmware anyway
	monkeypatch.setattr(SysInfo, 'is_vm', staticmethod(lambda: is_vm))
	installed = set(ArchConfig().firmware.packages())
	assert _resolve.collect({}) & set(FULL_FIRMWARE) == installed


def test_resolve_reads_null_as_unset() -> None:
	# the loader strips nulls before any default applies: zram stays on, and
	# the privilege escalation stays sudo
	user: Any = {'username': 'a', 'elev': True}
	nulled: Any = {
		'kernels': None,
		'swap': {'zram': None},
		'auth_config': {'privilege_escalation': None, 'users': [user]},
	}
	unset: Any = {'swap': {}, 'auth_config': {'users': [user]}}
	assert _resolve.collect(nulled) == _resolve.collect(unset)


def test_resolve_skips_users_the_install_skips() -> None:
	# User.parse_arguments drops an entry without a username, shell, stash
	# and elevation with it
	ghost: Any = {
		'username': '',
		'elev': True,
		'shell': 'fish',
		'stash_urls': ['https://example.invalid/dots'],
	}
	assert _resolve.collect(
		{'auth_config': {'users': [ghost]}}
	) == _resolve.collect({})


@pytest.mark.parametrize('elev', [True, False])
@pytest.mark.parametrize('enc_password', ['$y$hash', None])
def test_resolve_lists_privilege_escalation_for_elevated_users_only(
	elev: bool, enc_password: str | None
) -> None:
	# create_users straps it for an elevated user with a password. A saved
	# config never holds one and the menu asks for it again, so count takes
	# it as given
	user: Any = {'username': 'a', 'elev': elev}
	if enc_password:
		user['enc_password'] = enc_password
	raw: Any = {'auth_config': {'privilege_escalation': 'doas', 'users': [user]}}
	assert ('opendoas' in _resolve.collect(raw)) == elev
	assert 'sudo' not in _resolve.collect({})


@pytest.mark.parametrize('priv_esc', [None, *PrivilegeEscalation], ids=str)
def test_resolve_lists_the_aur_bootstrap_where_it_builds(
	priv_esc: PrivilegeEscalation | None,
) -> None:
	# run_grimoire_installation builds through sudo, doas or su and skips
	# run0: read from a config saved with each choice
	auth: Any = AuthenticationConfiguration(privilege_escalation=priv_esc).json()
	auth['users'] = [{'username': 'a', 'elev': True}]
	raw: Any = {'auth_config': auth, 'aur_packages': ['yay']}
	builds = priv_esc in aur._TEMP_RULES
	assert builds == (priv_esc is not PrivilegeEscalation.Run0)
	assert ('fakeroot' in _resolve.collect(raw)) == builds


@pytest.mark.parametrize(
	'profiles', [[], [{'main': 'server'}], [{'main': 'desktop'}]], ids=str
)
def test_resolve_agrees_with_the_install_on_greeter(
	profiles: Any,  # noqa: ANN401
) -> None:
	# install_profile_config skips a greeter no selected profile supports
	raw: Any = {'profiles': profiles, 'greeter': 'sddm'}
	config = ProfileHandler().parse_config(raw)
	installed = bool(config.profiles) and config.is_greeter_supported()
	assert ('sddm' in _resolve.collect({'profile_config': raw})) == installed


def test_resolve_defaults_the_compositor_like_the_profile() -> None:
	# no custom_settings in the config: the profile's own default, count
	# raised KeyError
	entry: Any = {'main': 'desktop', 'details': ['dms']}
	profile = ProfileHandler().parse_profile_config(entry)
	assert profile is not None
	installed = set(profile.current_selection[0].effective_packages())
	assert installed <= _resolve.collect({'profile_config': {'profiles': [entry]}})


@pytest.mark.parametrize('main', [None, '', 'nope', 'desktop'])
def test_resolve_skips_profile_entries_the_install_drops(main: str | None) -> None:
	# no profile for main: parse_profile_config drops the entry, details and
	# their settings with it
	entry: Any = {
		'main': main,
		'details': ['sway'],
		'custom_settings': {'sway': {'seat_access': 'seatd'}},
	}
	raw: Any = {'profile_config': {'profiles': [entry]}}
	installed = bool(ProfileHandler().parse_config({'profiles': [entry]}).profiles)
	assert installed == (main == 'desktop')

	added = _resolve.collect(raw) - _resolve.collect({})
	assert ({'sway', 'seatd'} <= added) == installed
	assert bool(added) == installed


@pytest.mark.parametrize(
	'details', [['dms', 'noctalia', 'sway'], ['noctalia', 'sway', 'dms']], ids=str
)
def test_resolve_keeps_one_shell_like_the_install(details: list[str]) -> None:
	# one_shell keeps the first shell picked, count added both
	entry: Any = {'main': 'desktop', 'details': details}
	profile = ProfileHandler().parse_profile_config(entry)
	assert profile is not None
	installed = {
		pkg
		for sub in profile.current_selection
		for pkg in sub.effective_packages()
	}
	every = {pkg for name in details for pkg in SCHEMA['profiles'][name]}
	dropped = every - installed
	assert dropped

	pkgs = _resolve.collect({'profile_config': {'profiles': [entry]}})
	assert installed <= pkgs
	assert not dropped & pkgs


_SEATD: Any = {'seat_access': 'seatd'}

# one entry of each shape parse_profile_config and Profile.install() tell
# apart. A 'path' names custom code below, written to a file for the test
_PROFILE_SHAPES: dict[str, Any] = {
	'seat picked': {
		'main': 'desktop',
		'details': ['sway'],
		'custom_settings': {'sway': _SEATD},
	},
	'seat package excluded': {
		'main': 'desktop',
		'details': ['sway'],
		'custom_settings': {'sway': {**_SEATD, 'excluded_packages': ['seatd']}},
	},
	'seat key on a profile that never asks': {
		'main': 'desktop',
		'details': ['gnome'],
		'custom_settings': {'gnome': _SEATD},
	},
	'xorg selection': {'main': 'desktop', 'details': ['i3-wm']},
	'two shells': {'main': 'desktop', 'details': ['dms', 'noctalia']},
	'unknown detail': {'main': 'desktop', 'details': ['nope', 'kde-plasma']},
	'settings without the compositor': {
		'main': 'desktop',
		'details': ['dms'],
		'custom_settings': {'dms': {'excluded_packages': ['niri']}},
	},
	'null compositor': {
		'main': 'desktop',
		'details': ['dms'],
		'custom_settings': {'dms': {'dms_compositor': None}},
	},
	'server': {'main': 'server', 'details': ['sshd', 'docker']},
	# only desktop and server strap their selection
	'main that straps nothing': {
		'main': 'minimal',
		'details': ['sway'],
		'custom_settings': {'sway': _SEATD},
	},
	'xorg main': {'main': 'xorg', 'details': ['i3-wm']},
	# it answers for its own display server, not its selection's
	'leaf as main': {'main': 'sway', 'details': ['i3-wm']},
	# dropped whole
	'unknown main': {'main': 'nope', 'details': ['sway']},
	'no main': {'details': ['sway']},
	'main under itself': {'main': 'desktop', 'details': ['desktop', 'sway']},
	'null details': {'main': 'desktop', 'details': None},
	# custom code, loaded for real or not at all
	'example profile': {'path': 'example', 'details': ['xfce4']},
	'missing file': {'path': '/nowhere.py', 'details': ['sway']},
	'missing file, stock main': {
		'path': '/nowhere.py',
		'main': 'desktop',
		'details': ['sway'],
	},
	'custom file, main that straps nothing': {
		'path': 'example',
		'main': 'minimal',
		'details': ['sway'],
	},
	'custom code under a stock name': {
		'path': 'own sway',
		'main': 'desktop',
		'details': ['sway'],
	},
	'custom desktop under the stock name': {
		'path': 'own desktop',
		'details': ['i3-wm'],
	},
	'custom profile without install()': {'path': 'bare', 'details': ['sway']},
	'custom profile with install()': {'path': 'strapping', 'details': ['sway']},
}

_CUSTOM_CODE = {
	'example': (Path(__file__).parents[1] / 'examples' / 'custom.py').read_text(),
	'own sway': """
from archinstoo.default_profiles.desktops.sway import SwayProfile

class OwnSway(SwayProfile):
	@property
	def packages(self):
		return [*super().packages, 'waybar', 'fuzzel']
""",
	'own desktop': """
from archinstoo.default_profiles.desktop import DesktopProfile

class OwnDesktop(DesktopProfile):
	@property
	def packages(self):
		return ['vlc']
""",
	'bare': """
from archinstoo.lib.models.profile import ProfileType
from archinstoo.lib.profile.base import Profile

class Bare(Profile):
	def __init__(self):
		super().__init__('Bare', ProfileType.Custom, packages=['htop'])
""",
	'strapping': """
from archinstoo.lib.models.profile import ProfileType
from archinstoo.lib.profile.base import Profile

class Strapping(Profile):
	def __init__(self):
		super().__init__('Strapping', ProfileType.Custom, packages=['htop'])

	def install(self, install_session):
		install_session.add_additional_packages(self.effective_packages())
		for sub in self.current_selection:
			install_session.add_additional_packages(sub.effective_packages())
""",
}


@pytest.mark.parametrize('greeter', [None, 'sddm'])
@pytest.mark.parametrize('shape', _PROFILE_SHAPES)
def test_resolve_straps_what_install_profile_config_does(
	shape: str, greeter: str | None, tmp_path: Path
) -> None:
	entry = dict(_PROFILE_SHAPES[shape])
	if code := _CUSTOM_CODE.get(entry.get('path', '')):
		custom = tmp_path / 'custom.py'
		custom.write_text(code)
		entry['path'] = str(custom)
	raw: Any = {'profiles': [entry], 'greeter': greeter}

	# everything the install hands to pacstrap for these profiles
	session = MagicMock(target=tmp_path, kernels=['linux'])
	handler = ProfileHandler()
	handler.install_profile_config(session, handler.parse_config(raw))
	strapped: set[str] = set()
	for call in session.add_additional_packages.call_args_list:
		(pkgs,) = call.args
		strapped.update([pkgs] if isinstance(pkgs, str) else pkgs)

	counted = _resolve.collect({'profile_config': raw})
	assert strapped <= counted
	assert counted - _resolve.collect({}) <= strapped


@pytest.mark.parametrize('disk', [{}, [], '', 0, False], ids=repr)
def test_resolve_reads_an_empty_disk_section_as_unset(
	disk: Any,  # noqa: ANN401
) -> None:
	# from_config ignores an empty section whatever its type, the snapshot
	# check asked it for its layout
	assert _resolve.collect({'disk_config': disk}) == _resolve.collect({})


def test_resolve_skips_deleted_partitions() -> None:
	# minimal_installation prepares no filesystem for a partition it removes
	disk: Any = {
		'device_modifications': [
			{
				'partitions': [
					{'status': 'delete', 'fs_type': 'btrfs'},
					{'status': 'create', 'fs_type': 'xfs'},
				]
			}
		]
	}
	assert _resolve._filesystem_packages(disk) == {'xfsprogs'}


_DEFAULT_ROOT = [{'name': '@', 'mountpoint': '/'}]


@pytest.mark.parametrize(
	('vol', 'installed'),
	[
		(
			{
				'status': 'create',
				'fs_type': 'btrfs',
				'btrfs': _DEFAULT_ROOT,
			},
			True,
		),
		(
			{
				'status': 'modify',
				'fs_type': 'btrfs',
				'btrfs': _DEFAULT_ROOT,
			},
			True,
		),
		(
			{
				'status': 'existing',
				'fs_type': 'btrfs',
				'btrfs': _DEFAULT_ROOT,
			},
			False,
		),
		(
			{'status': 'create', 'fs_type': 'ext4', 'btrfs': _DEFAULT_ROOT},
			False,
		),
		({'status': 'create', 'fs_type': 'btrfs'}, False),
		(
			{
				'status': 'create',
				'fs_type': 'btrfs',
				'btrfs': [{'name': '@root', 'mountpoint': '/'}],
			},
			False,
		),
	],
	ids=['create', 'modify', 'untouched', 'ext4', 'no-subvols', 'other-root'],
)
@pytest.mark.parametrize('lvm', [False, True])
def test_resolve_lists_snapshots_on_a_default_btrfs_layout_only(
	vol: Any,  # noqa: ANN401
	installed: bool,
	lvm: bool,
) -> None:
	# guided asks offers_snapshots() first, on partitions and LVM volumes
	# alike; count took any snapshot_config
	disk: Any = {
		'config_type': 'default-layout',
		'btrfs_options': {'snapshot_config': {'type': 'snapper'}},
	}
	if lvm:
		disk['lvm_config'] = {'vol_groups': [{'volumes': [vol]}]}
	else:
		disk['device_modifications'] = [{'partitions': [vol]}]
	raw: Any = {'disk_config': disk, 'bootloader_config': {'bootloader': 'grub'}}

	pkgs = _resolve.collect(raw)
	assert ('snapper' in pkgs) == installed
	assert ('grub-btrfs' in pkgs) == installed


@pytest.mark.parametrize('config_type', ['manual-partitioning', None])
def test_resolve_lists_no_snapshots_off_the_default_layout(
	config_type: str | None,
) -> None:
	# @ at / on a manual layout is still not the default one
	disk: Any = {
		'config_type': config_type,
		'btrfs_options': {'snapshot_config': {'type': 'snapper'}},
		'device_modifications': [
			{
				'partitions': [
					{
						'status': 'create',
						'fs_type': 'btrfs',
						'btrfs': _DEFAULT_ROOT,
					}
				]
			}
		],
	}
	raw: Any = {'disk_config': disk, 'bootloader_config': {'bootloader': 'grub'}}

	assert 'snapper' not in _resolve.collect(raw)


# -- reverse cover -----------------------------------------------------------


def _string_consts(tree: ast.Module) -> dict[str, str]:
	return {
		target.id: node.value.value
		for node in ast.walk(tree)
		if isinstance(node, ast.Assign)
		and isinstance(node.value, ast.Constant)
		and isinstance(node.value.value, str)
		for target in node.targets
		if isinstance(target, ast.Name)
	}


def _named_lists(trees: list[ast.Module]) -> dict[str, set[str]]:
	# NAME = ['pkg', ...] at module level, wherever it is defined: the
	# installer imports these and straps them by name (RAID_PACKAGES)
	lists: dict[str, set[str]] = {}
	for tree in trees:
		consts = _string_consts(tree)
		for node in tree.body:
			targets: list[ast.expr]
			value: ast.expr | None
			if isinstance(node, ast.Assign):
				targets, value = node.targets, node.value
			elif isinstance(node, ast.AnnAssign):
				targets, value = [node.target], node.value
			else:
				continue
			if not isinstance(value, ast.List | ast.Tuple):
				continue
			for target in targets:
				# constants only: a local of that name in some
				# other module is not this list
				if isinstance(target, ast.Name) and target.id.isupper():
					lists.setdefault(target.id, set()).update(
						_literals(value, consts, {})
					)
	return lists


def _literals(
	node: ast.expr | None, consts: dict[str, str], lists: dict[str, set[str]]
) -> set[str]:
	if isinstance(node, ast.Constant) and isinstance(node.value, str):
		return {node.value}
	if isinstance(node, ast.Name):
		# a string constant of the module, or a list one of any module
		if node.id in consts:
			return {consts[node.id]}
		return lists.get(node.id, set())
	if isinstance(node, ast.List | ast.Tuple):
		return {
			name
			for elt in node.elts
			for name in _literals(elt, consts, lists)
		}
	return set()


def _installed_literals() -> dict[str, set[str]]:
	# every package name the package installs outright, anywhere: handed to
	# add_additional_packages/strap, appended to _base_packages, or returned as
	# a literal list from a *_packages property. A list constant passed by its
	# bare name counts, whichever module holds it. Anything computed (a splice,
	# a sum, an f-string, an enum lookup) drops out
	found: dict[str, set[str]] = {}

	def record(name: str, path: Path) -> None:
		found.setdefault(name, set()).add(
			str(path.relative_to(Path(installer.__file__).parents[1]))
		)

	paths = sorted(Path(installer.__file__).parent.parent.rglob('*.py'))
	trees = {path: ast.parse(path.read_text()) for path in paths}
	lists = _named_lists(list(trees.values()))

	for path, tree in trees.items():
		consts = _string_consts(tree)

		def literals(
			node: ast.expr,
			consts: dict[str, str] = consts,
		) -> set[str]:
			return _literals(node, consts, lists)

		for node in ast.walk(tree):
			# install calls
			if isinstance(node, ast.Call) and isinstance(
				node.func, ast.Attribute
			):
				installs = node.func.attr in {
					'add_additional_packages',
					'strap',
				} or (
					node.func.attr in {'append', 'extend'}
					and getattr(node.func.value, 'attr', '')
					== '_base_packages'
				)
				if installs:
					for arg in node.args:
						for name in literals(arg):
							record(name, path)

			# `def <x>_packages(...)` returning a literal list.
			# only a list or tuple counts: menu helpers of the same
			# shape return display text
			if isinstance(node, ast.FunctionDef) and (
				node.name == 'packages'
				or node.name.endswith('_packages')
			):
				for stmt in ast.walk(node):
					if isinstance(stmt, ast.Return) and isinstance(
						stmt.value, ast.List | ast.Tuple
					):
						for name in literals(stmt.value):
							record(name, path)

	return found


def test_every_installed_package_is_in_the_schema() -> None:
	# the reverse of the generator: a package some codepath grew that no
	# section claims is invisible to count and nvchecker
	known = schema.package_names(SCHEMA)
	missing = {
		name: sorted(where)
		for name, where in _installed_literals().items()
		if name not in known
	}
	assert not missing, (
		f'packages installed by code that no schema section lists: {missing}'
	)


# the sections count does not read; nvchecker still tracks what they list
_NOT_READ = {
	# disk_encryption is never written to a config (the password would go
	# with it)
	'fido2',
	# an md array is found on the mounted devices of a pre-mount layout,
	# which the config does not describe
	'raid',
	# the saved value is the package name itself (seat_packages), and count
	# takes it from there like the install does
	'seat_access',
}


def test_resolve_reads_every_section() -> None:
	# a section nobody consumes silently does nothing. picked sections are read
	# by construction; _resolve reads the rest as SCHEMA['x'] or _flat('x').
	# Looked for as exactly that: a config key of the same name is no read
	source = Path(_resolve.__file__).read_text()
	read = {
		key
		for found in re.findall(r"SCHEMA\['(\w+)'\]|_flat\('(\w+)'\)", source)
		for key in found
		if key
	}
	picked = {s.key for s in _PICKED}
	unread = set(SCHEMA) - read - picked
	assert unread == _NOT_READ, (
		f'sections _resolve.py never reads: {sorted(unread - _NOT_READ)}; '
		f'exempted but now read: {sorted(_NOT_READ - unread)}'
	)


# -- nvchecker/NVGEN ---------------------------------------------------------
#
# NVGEN tracks package versions from schema.toml plus the two enums no section
# is generated from: kernels and vendor firmware, which a config names
# directly. It parses those enums statically (ast) to stay
# importable without the archinstoo runtime, so the checks below are: the parse
# still matches the real enums, the committed nvchecker.toml still covers what
# they yield, and every other enum of package names is in a section.

_NVDIR = Path(__file__).parents[2] / 'nvchecker'

# enum NVGEN reads -> live class, per PKG_ENUMS
_NVGEN_ENUMS: dict[str, type[Enum]] = {
	'Kernel': Kernel,
	'FirmwareVendor': FirmwareVendor,
}


def _load_nvgen() -> ModuleType:
	# NVGEN is an extensionless script; import it by path. Everything but main()
	# is definitions, so importing has no side effects.
	path = _NVDIR / 'NVGEN'
	if not path.is_file():
		pytest.skip('nvchecker/NVGEN not present')

	# no spec: typeshed types its loader as LoaderProtocol, which
	# SourceFileLoader does not match. NVGEN finds its files from __file__
	module = ModuleType('nvgen')
	module.__file__ = str(path)
	importlib.machinery.SourceFileLoader('nvgen', str(path)).exec_module(module)
	return module


def test_nvgen_enum_paths_resolve() -> None:
	nvgen = _load_nvgen()
	names = [class_name for _, class_name, _ in nvgen.PKG_ENUMS]
	assert names == list(_NVGEN_ENUMS), (
		f'NVGEN PKG_ENUMS drifted from the enums under test: {names}'
	)
	for path, class_name, _ in nvgen.PKG_ENUMS:
		assert path.is_file(), (
			f'NVGEN points {class_name} at a missing file: {path}'
		)


def test_nvgen_enum_parse_matches_code() -> None:
	# guards the static parse: a member turned into a computed value, or an enum
	# moved to another module, would silently drop packages from tracking.
	# private members are skipped by both sides on purpose
	nvgen = _load_nvgen()
	for path, class_name, _ in nvgen.PKG_ENUMS:
		parsed = nvgen.enum_values(path, class_name)
		live = {
			e.value
			for e in _NVGEN_ENUMS[class_name]
			if not e.name.startswith('_')
		}
		assert parsed == live, (
			f'NVGEN parse of {class_name} drifted: '
			f'parsed-only={sorted(parsed - live)} '
			f'code-only={sorted(live - parsed)}'
		)


def test_schema_lists_what_the_other_package_enums_name() -> None:
	# NVGEN takes these from schema.toml alone: a member in no section would
	# drop out of tracking unseen
	named = {p.value for p in GfxPackage} | {s.value for s in SeatAccess}
	missing = sorted(named - schema.package_names(SCHEMA))
	assert not missing, f'package enum members in no schema section: {missing}'


def test_nvgen_toml_tracks_code_packages() -> None:
	# the generated toml is committed; re-run `./NVGEN gen` when an enum changes
	nvgen = _load_nvgen()
	toml_path = _NVDIR / 'nvchecker.toml'
	if not toml_path.is_file():
		pytest.skip('nvchecker/nvchecker.toml not generated')

	tracked = set(tomllib.loads(toml_path.read_text())) - {'__config__'}
	missing = sorted(nvgen.code_packages() - tracked)
	assert not missing, (
		f'nvchecker.toml is stale, run `./NVGEN gen`: missing {missing}'
	)


def test_nvgen_shares_the_installer_modules() -> None:
	# NVGEN path-loads lib/schema.py and lib/pm/groups.py rather than keeping
	# its own loader and group expansion; those copies are what drifted before.
	# also proves both modules stay loadable without the archinstoo runtime
	nvgen = _load_nvgen()
	assert Path(schema.__file__) == nvgen.SCHEMA_MODULE, (
		f'NVGEN loads a different schema module: {nvgen.SCHEMA_MODULE}'
	)
	assert Path(groups.__file__) == nvgen.GROUPS_MODULE, (
		f'NVGEN loads a different groups module: {nvgen.GROUPS_MODULE}'
	)
	assert nvgen.schema_mod.SCHEMA == SCHEMA
	assert nvgen.groups_mod.parse(_SGG_OUTPUT) == groups.parse(_SGG_OUTPUT)


# -- pacman groups (lib/pm/groups.py) ----------------------------------------
#
# Some schema entries are groups, not packages. pactree reports them as
# unknown, so resolve_deps() expands them first or the members and their whole
# closure vanish from the count estimate.

_SGG_OUTPUT = """mate caja
mate marco
xfce4-goodies xfburn

"""


def test_parse_reads_sgg_pairs() -> None:
	assert groups.parse(_SGG_OUTPUT) == {
		'mate': {'caja', 'marco'},
		'xfce4-goodies': {'xfburn'},
	}


def test_expand_replaces_groups_with_members(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(groups, 'sync', lambda: groups.parse(_SGG_OUTPUT))

	# 'nano' is a package, not a group, and must survive untouched
	assert groups.expand({'mate', 'xfce4-goodies', 'nano'}) == {
		'caja',
		'marco',
		'xfburn',
		'nano',
	}


def test_resolve_uses_the_shared_modules() -> None:
	# _resolve must not grow its own copies again
	resolve_ns = vars(_resolve)
	assert resolve_ns['expand'] is groups.expand
	assert resolve_ns['SCHEMA'] is SCHEMA


def test_schema_group_entries_are_not_treated_as_packages() -> None:
	# guards the inputs the expansion exists for: these schema profile entries
	# are pacman groups today, so they must never be counted as single packages
	known_groups = {
		'budgie',
		'cosmic',
		'deepin',
		'lxqt',
		'mate',
		'mate-extra',
		'xfce4',
		'xfce4-goodies',
	}
	schema_entries = {p for pkgs in SCHEMA['profiles'].values() for p in pkgs}
	present = known_groups & schema_entries
	assert present, (
		'no group entries left in schema profiles; drop expand() if '
		'that is intentional'
	)
