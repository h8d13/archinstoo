import argparse
import dataclasses
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from archinstoo.lib.args import ArchConfig, ArchConfigHandler
from archinstoo.lib.cli import Arguments
from archinstoo.lib.models.applications import (
	ApplicationConfiguration,
	Audio,
	AudioConfiguration,
	BluetoothConfiguration,
	Editor,
	EditorConfiguration,
	Firewall,
	FirewallConfiguration,
	Management,
	ManagementConfiguration,
	Monitor,
	MonitorConfiguration,
	PowerManagement,
	PowerManagementConfiguration,
	PrintServiceConfiguration,
	Security,
	SecurityConfiguration,
	ThunderboltConfiguration,
)
from archinstoo.lib.models.authentication import (
	AuthenticationConfiguration,
	PrivilegeEscalation,
)
from archinstoo.lib.models.bootloader import Bootloader, BootloaderConfiguration
from archinstoo.lib.models.device import DiskLayoutConfiguration, DiskLayoutType, Size
from archinstoo.lib.models.graphics import GfxDriver
from archinstoo.lib.models.localization import LocaleConfiguration
from archinstoo.lib.models.mirrors import (
	CustomRepository,
	CustomServer,
	MirrorRegion,
	PacmanConfiguration,
	SignCheck,
	SignOption,
)
from archinstoo.lib.models.network import NetworkConfiguration, Nic, NicType
from archinstoo.lib.models.packages import Repository
from archinstoo.lib.models.profile import GreeterType
from archinstoo.lib.models.service import UserService
from archinstoo.lib.models.swap import SwapConfiguration
from archinstoo.lib.models.users import Password, Shell, User
from archinstoo.lib.serialize import JSON, strip_none

if TYPE_CHECKING:
	import pytest


def test_default_args(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr('sys.argv', ['archinstoo'])
	handler = ArchConfigHandler()
	args = handler.args
	assert args == Arguments(
		config=None,
		config_url=None,
		dry_run=False,
		script='guided',
		mountpoint=Path('/mnt'),
		skip_ntp=False,
		skip_wkd=False,
		skip_boot=False,
		debug=False,
		offline=False,
		advanced=False,
	)


def test_correct_parsing_args(
	monkeypatch: pytest.MonkeyPatch,
	config_fixture: Path,
) -> None:
	monkeypatch.setattr(
		'sys.argv',
		[
			'archinstoo',
			'--config',
			str(config_fixture),
			'--config-url',
			'https://example.com',
			'--script',
			'execution_script',
			'--mountpoint',
			'/tmp',
			'--skip-ntp',
			'--skip-wkd',
			'--skip-boot',
			'--debug',
			'--offline',
			'--advanced',
			'--dry-run',
		],
	)

	handler = ArchConfigHandler()
	args = handler.args

	assert args == Arguments(
		config=config_fixture,
		config_url='https://example.com',
		dry_run=True,
		script='execution_script',
		mountpoint=Path('/tmp'),
		skip_ntp=True,
		skip_wkd=True,
		skip_boot=True,
		debug=True,
		offline=True,
		advanced=True,
	)


def test_flags_match_arguments_dataclass(monkeypatch: pytest.MonkeyPatch) -> None:
	# Every parser flag lands in an Arguments field and vice versa,
	# so a flag can't be added or removed on one side only.
	# SUPPRESS-default actions (--version) never reach the namespace.
	monkeypatch.setattr('sys.argv', ['archinstoo'])
	handler = ArchConfigHandler()
	dests = {
		action.dest
		for action in handler._parser._actions
		if action.default is not argparse.SUPPRESS
	}
	fields = {field.name for field in dataclasses.fields(Arguments)}
	assert dests == fields


def test_flags_match_man_page(monkeypatch: pytest.MonkeyPatch) -> None:
	# Man page documents exactly the parser's flag set (docs drift guard).
	monkeypatch.setattr('sys.argv', ['archinstoo'])
	handler = ArchConfigHandler()
	flags = {
		opt
		for action in handler._parser._actions
		for opt in action.option_strings
		if opt.startswith('--')
	}

	man_path = Path(__file__).parent.parent / 'docs' / 'archinstoo.1'
	man = man_path.read_text().replace('\\-', '-')
	documented = set(re.findall(r'--[a-z][a-z-]*', man))
	documented.discard('--help')  # handled in __init__, parser has add_help=False

	assert documented == flags


def test_config_file_parsing(
	monkeypatch: pytest.MonkeyPatch,
	config_fixture: Path,
) -> None:
	# as in test_example_config_parsing: a host's own /dev/sda stays out of it
	monkeypatch.setattr(
		'archinstoo.lib.disk.device_handler.DeviceHandler.get_device',
		lambda self, path: None,
	)
	monkeypatch.setattr(
		'sys.argv',
		[
			'archinstoo',
			'--config',
			str(config_fixture),
		],
	)

	handler = ArchConfigHandler()
	arch_config = handler.config

	# TODO: Use the real values from the test fixture instead of
	# clearing out the entries
	arch_config.disk_config.device_modifications = []  # type: ignore[union-attr]

	# Profile objects compare by identity, so check separately by name
	assert arch_config.profile_config is not None
	assert arch_config.profile_config.profiles
	assert arch_config.profile_config.profiles[0].name == 'desktop'
	assert arch_config.profile_config.greeter == GreeterType.Lightdm
	assert arch_config.gfx_driver == GfxDriver.AllOpenSource

	# Clear profile_config for main comparison
	arch_config.profile_config = None
	arch_config.gfx_driver = None

	assert arch_config == ArchConfig(
		script='test_script',
		app_config=ApplicationConfiguration(
			bluetooth_config=BluetoothConfiguration(enabled=True),
			thunderbolt_config=ThunderboltConfiguration(enabled=True),
			audio_config=AudioConfiguration(audio=Audio.PIPEWIRE),
			print_service_config=PrintServiceConfiguration(enabled=True),
			firewall_config=FirewallConfiguration(firewall=Firewall.UFW),
			management_config=ManagementConfiguration(
				tools=[Management.GIT, Management.MAN]
			),
			monitor_config=MonitorConfiguration(monitor=Monitor.HTOP),
			editor_config=EditorConfiguration(editor=Editor.VIM),
			power_management_config=PowerManagementConfiguration(
				power_management=PowerManagement.PPD
			),
			security_config=SecurityConfiguration(
				tools=[Security.APPARMOR, Security.FIREJAIL]
			),
		),
		auth_config=AuthenticationConfiguration(
			users=[
				User(
					username='user_name',
					password=Password(enc_password='password_hash'),
					elev=True,
					groups=['wheel', 'adm', 'log'],
					shell=Shell.FISH,
				),
			],
			privilege_escalation=PrivilegeEscalation.Doas,
		),
		locale_config=LocaleConfiguration(
			kb_layout='us',
			sys_lang='en_US',
			sys_enc='UTF-8',
			console_font='ter-v16b',
		),
		disk_config=DiskLayoutConfiguration(
			config_type=DiskLayoutType.Default,
			device_modifications=[],
			lvm_config=None,
			mountpoint=None,
		),
		profile_config=None,
		pacman_config=PacmanConfiguration(
			mirror_regions=[
				MirrorRegion(
					name='Australia',
					urls=[
						'http://archlinux.mirror.digitalpacific.com.au/$repo/os/$arch'
					],
				),
			],
			custom_servers=[
				CustomServer('https://mymirror.com/$repo/os/$arch')
			],
			optional_repositories=[Repository.Testing],
			custom_repositories=[
				CustomRepository(
					name='myrepo',
					url='https://myrepo.com/$repo/os/$arch',
					sign_check=SignCheck.Required,
					sign_option=SignOption.TrustAll,
				),
			],
			pacman_options=['Color', 'ILoveCandy'],
			parallel_downloads=66,
		),
		network_config=NetworkConfiguration(
			type=NicType.MANUAL,
			nics=[
				Nic(
					iface='eno1',
					ip='192.168.1.15/24',
					dhcp=True,
					gateway='192.168.1.1',
					dns=[
						'192.168.1.1',
						'9.9.9.9',
					],
				),
			],
		),
		bootloader_config=BootloaderConfiguration(
			bootloader=Bootloader.Systemd,
			uki=False,
			removable=False,
			serial_console='ttyS0,115200',
		),
		hostname='archy',
		kernels=['linux-zen'],
		ntp=True,
		packages=['firefox'],
		swap=SwapConfiguration(zram=False, hibernation=False),
		timezone='UTC',
		services=[
			'service_1',
			'service_2',
			UserService(
				unit='syncthing.service', user='testuser', linger=True
			),
		],
		custom_commands=["echo 'Hello, World!'"],
	)


def test_example_config_parsing(
	monkeypatch: pytest.MonkeyPatch,
	example_config_fixture: Path,
) -> None:
	# the example names /dev/nvme0n1; on a runner that has one, its partitions
	# get validated against that disk's real geometry. Pin the device to absent
	# so parsing exercises the config, never the host
	monkeypatch.setattr(
		'archinstoo.lib.disk.device_handler.DeviceHandler.get_device',
		lambda self, path: None,
	)
	monkeypatch.setattr(
		'sys.argv',
		[
			'archinstoo',
			'--config',
			str(example_config_fixture),
		],
	)

	handler = ArchConfigHandler()
	arch_config = handler.config

	assert arch_config.disk_config is not None
	assert arch_config.profile_config is not None
	assert arch_config.auth_config is not None
	assert arch_config.auth_config.users


def test_example_config_partitions(example_config_fixture: Path) -> None:
	# partition entries are only parsed when the configured device is present on
	# the machine, which the parse test above pins to never, so read them raw
	config = json.loads(example_config_fixture.read_text())
	device_modifications = config['disk_config']['device_modifications']

	assert device_modifications

	for device in device_modifications:
		partitions = device['partitions']

		assert partitions

		previous_end = None

		for partition in partitions:
			assert 'dev_path' in partition

			start = Size.parse_args(partition['start'])
			end = start + Size.parse_args(partition['size'])

			assert start.is_valid_start()

			if previous_end is not None:
				assert start >= previous_end

			previous_end = end


def test_privilege_escalation_survives_a_saved_config() -> None:
	# the file is what resume and --config read: None used to be written as
	# null, dropped on save, and read back as the sudo default
	for choice in (None, *PrivilegeEscalation):
		# with a user: an auth section left empty is not saved at all
		auth = AuthenticationConfiguration(
			users=[User('ada', None, True)], privilege_escalation=choice
		)
		config = ArchConfig(auth_config=auth)
		saved = json.loads(json.dumps(config.safe_json(), cls=JSON))
		loaded = ArchConfig.from_config(saved).auth_config

		assert loaded is not None
		assert loaded.privilege_escalation is choice
		if choice is None:
			assert saved['auth_config']['privilege_escalation'] == 'none'

	# the spellings of none parse_arg accepts. A null only gets this far
	# where the file is read raw (resume): --config strips it first, and
	# there, as for an absent key, it is sudo
	for unset in ('none', '', None):
		parsed = AuthenticationConfiguration.parse_arg(
			{'privilege_escalation': unset}
		)
		assert parsed.privilege_escalation is None
	assert strip_none({'privilege_escalation': None}) == {}
	assert (
		AuthenticationConfiguration.parse_arg({}).privilege_escalation
		is PrivilegeEscalation.Sudo
	)
