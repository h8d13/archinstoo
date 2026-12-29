from typing import TYPE_CHECKING

import pytest

from archinstoo.lib import hardware
from archinstoo.lib.models.firmware import (
	FirmwareConfiguration,
	FirmwareType,
	FirmwareVendor,
)

if TYPE_CHECKING:
	from pathlib import Path


# -- hardware probes -------------------------------------------------------------


@pytest.mark.parametrize(
	('modules', 'sof', 'alsa'),
	[
		(['snd_hda_intel'], False, False),
		(['snd_sof', 'snd_sof_pci_intel_tgl'], True, False),
		(['snd_hda_intel', 'snd_hda_codec_ca0132'], False, True),
		(['snd_vx_lib', 'snd_pcm'], False, True),
	],
)
def test_sound_firmware_from_loaded_modules(
	monkeypatch: pytest.MonkeyPatch,
	tmp_path: Path,
	modules: list[str],
	sof: bool,
	alsa: bool,
) -> None:
	# /proc/modules: name size refcount deps state address
	proc_modules = tmp_path / 'modules'
	proc_modules.write_text(
		''.join(f'{m} 16384 0 - Live 0x0000000000000000\n' for m in modules)
	)
	monkeypatch.setattr(hardware, '_PROC_MODULES', proc_modules)
	monkeypatch.setattr(hardware, '_sys_info', hardware._SysInfo())

	assert (
		hardware.SysInfo.requires_sof_fw(),
		hardware.SysInfo.requires_alsa_fw(),
	) == (sof, alsa)


@pytest.mark.parametrize(('virt', 'is_vm'), [(b'none\n', False), (b'kvm\n', True)])
def test_is_vm_forks_once(
	monkeypatch: pytest.MonkeyPatch, virt: bytes, is_vm: bool
) -> None:
	# gates microcode and the firmware default
	calls: list[str] = []

	def fake_syscommand(cmd: str) -> list[bytes]:
		calls.append(cmd)
		return [virt]

	monkeypatch.setattr(hardware, 'SysCommand', fake_syscommand)
	info = hardware._SysInfo()

	assert (info.is_vm, info.is_vm) == (is_vm, is_vm)
	assert calls == ['systemd-detect-virt']


# -- configuration ---------------------------------------------------------------


@pytest.mark.parametrize(
	('config', 'expected'),
	[
		(FirmwareConfiguration(), ['linux-firmware']),
		# the default per host: a guest needs no blobs
		(FirmwareConfiguration.default(is_vm=False), ['linux-firmware']),
		(FirmwareConfiguration.default(is_vm=True), []),
		(
			FirmwareConfiguration(vendors=[FirmwareVendor.MARVELL]),
			['linux-firmware', 'linux-firmware-marvell'],
		),
		# MINIMAL is an explicit opt-out, a stale pick does not leak through
		(
			FirmwareConfiguration(
				firmware_type=FirmwareType.MINIMAL,
				vendors=[FirmwareVendor.MARVELL],
			),
			[],
		),
		(
			FirmwareConfiguration(
				firmware_type=FirmwareType.VENDOR,
				vendors=[FirmwareVendor.INTEL],
			),
			['linux-firmware-intel'],
		),
	],
)
def test_firmware_packages(config: FirmwareConfiguration, expected: list[str]) -> None:
	assert config.packages() == expected


@pytest.mark.parametrize(
	'config',
	[
		FirmwareConfiguration(),
		FirmwareConfiguration(vendors=[FirmwareVendor.QCOM]),
		FirmwareConfiguration(
			firmware_type=FirmwareType.VENDOR,
			vendors=[FirmwareVendor.INTEL, FirmwareVendor.REALTEK],
		),
	],
)
def test_config_round_trip(config: FirmwareConfiguration) -> None:
	assert FirmwareConfiguration.parse_arg(config.json()) == config
