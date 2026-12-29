# The custom graphics driver: a hand-picked package list in place of a preset.
# Covers the one derived step (the nvidia-open dkms swap) on both the install
# path and the count mirror, and the config round trip that drops unknowns.
from types import SimpleNamespace
from typing import Any

import pytest

from archinstoo.lib.args import ArchConfig
from archinstoo.lib.models.graphics import (
	GFX_CUSTOM_CHOICES,
	GFX_PACKAGES,
	GfxDriver,
	GfxPackage,
	dkms_packages,
	gfx_custom_choices,
	gfx_drivers,
)
from archinstoo.lib.profile.profiles_handler import ProfileHandler
from archinstoo.scripts import _resolve

HYBRID = [GfxPackage.NvidiaOpen, GfxPackage.VulkanIntel, GfxPackage.Mesa]


def test_custom_choices_per_arch() -> None:
	x86 = set(gfx_custom_choices('x86_64'))
	arm = set(gfx_custom_choices('aarch64'))

	assert {GfxPackage.VulkanPanfrost, GfxPackage.VulkanFreedreno} <= arm - x86
	assert {GfxPackage.IntelMediaDriver, GfxPackage.VplGpuRt} <= x86 - arm
	# PCIe cards work on both: nvidia-open is prebuilt for ports' linux too
	assert {GfxPackage.NvidiaOpen, GfxPackage.VulkanRadeon} <= x86 & arm
	# both are slices of the pool the count mirror validates against
	assert x86 | arm == set(GFX_CUSTOM_CHOICES)


def test_drivers_per_arch() -> None:
	assert gfx_drivers('aarch64') == [
		GfxDriver.AmdOpenSource,
		GfxDriver.NvidiaOpenKernel,
		GfxDriver.NvidiaOpenSource,
		GfxDriver.MesaOpenSource,
		GfxDriver.VMSoftware,
		GfxDriver.VMVirtio,
		GfxDriver.Custom,
	]
	assert GfxDriver.MesaOpenSource not in gfx_drivers('x86_64')
	assert {GfxDriver.AllOpenSource, GfxDriver.IntelOpenSource} <= set(
		gfx_drivers('x86_64')
	)


@pytest.mark.parametrize(
	('kernels', 'expected'),
	[
		(['linux'], HYBRID),
		(None, HYBRID),
		(
			['linux-zen'],
			[
				GfxPackage.NvidiaOpenDkms,
				GfxPackage.VulkanIntel,
				GfxPackage.Mesa,
				GfxPackage.Dkms,
			],
		),
	],
)
def test_dkms_swap_only_touches_nvidia_open(
	kernels: list[str] | None, expected: list[GfxPackage]
) -> None:
	assert dkms_packages(HYBRID, kernels) == expected
	# nothing to swap: the list comes back as-is, not with a stray dkms
	assert dkms_packages([GfxPackage.Mesa], ['linux-zen']) == [GfxPackage.Mesa]


def test_presets_still_resolve_through_the_shared_swap() -> None:
	assert GfxDriver.NvidiaOpenKernel.gfx_packages(['linux-lts']) == [
		GfxPackage.NvidiaOpenDkms,
		GfxPackage.LibvaNvidiaDriver,
		GfxPackage.Dkms,
	]
	assert GfxDriver.Custom.gfx_packages(['linux-lts']) == []


@pytest.mark.parametrize(
	('custom', 'kernels', 'expected'),
	[
		(
			['nvidia-open', 'vulkan-intel', 'mesa'],
			['linux'],
			{'nvidia-open', 'vulkan-intel', 'mesa'},
		),
		(
			['nvidia-open', 'vulkan-intel', 'mesa'],
			['linux-zen'],
			{
				'nvidia-open-dkms',
				'dkms',
				'linux-zen-headers',
				'vulkan-intel',
				'mesa',
			},
		),
		# a name outside the pool never reaches pacman, and dkms
		# cannot be forced by hand
		(['mesa', 'nvidia-390xx', 'dkms'], ['linux'], {'mesa'}),
		(
			['nvidia-open', 'dkms', 'nvidia-open-dkms'],
			['linux'],
			{'nvidia-open'},
		),
		(
			['nvidia-open', 'dkms', 'nvidia-open-dkms'],
			['linux-zen'],
			{'nvidia-open-dkms', 'dkms', 'linux-zen-headers'},
		),
	],
)
def test_resolve_counts_the_custom_picks(
	custom: list[str], kernels: list[str], expected: set[str]
) -> None:
	assert _resolve._gfx_packages('custom', custom, kernels) == expected


@pytest.mark.parametrize(
	('raw', 'kept'),
	[
		(
			['mesa', 'vulkan-intel', 'not-a-package'],
			[GfxPackage.Mesa, GfxPackage.VulkanIntel],
		),
		# both come from the kernel list (dkms_packages), never from the config
		(['nvidia-open', 'dkms', 'nvidia-open-dkms'], [GfxPackage.NvidiaOpen]),
		# a nested list or an object is unhashable: dropped, not raised on
		(
			['mesa', ['vulkan-intel'], {'name': 'mesa'}, 3, None],
			[GfxPackage.Mesa],
		),
	],
	ids=['unknown', 'derived', 'not-a-name'],
)
def test_config_keeps_only_pickable_names(raw: Any, kept: list[GfxPackage]) -> None:  # noqa: ANN401
	parsed = ArchConfig.from_config({'gfx_driver': 'custom', 'gfx_packages': raw})
	assert parsed.gfx_driver is GfxDriver.Custom
	assert parsed.gfx_packages == kept
	assert parsed.safe_json()['gfx_packages'] == [p.value for p in kept]


def test_preset_driver_carries_no_list() -> None:
	plain = ArchConfig.from_config({'gfx_driver': 'mesa-open-source'})
	assert plain.gfx_packages == []


@pytest.mark.parametrize('driver', list(GfxDriver))
@pytest.mark.parametrize(
	'kernels', [['linux'], ['linux-zen'], ['linux', 'linux-lts', 'linux-zen']]
)
def test_count_matches_what_the_driver_install_straps(
	driver: GfxDriver, kernels: list[str]
) -> None:
	# headers included: a dkms module without them never builds
	picks = HYBRID if driver is GfxDriver.Custom else []
	installed: list[str] = []
	session = SimpleNamespace(
		kernels=kernels, add_additional_packages=installed.extend
	)

	ProfileHandler().install_gfx_driver(session, driver, picks)  # type: ignore[arg-type]

	counted = _resolve._gfx_packages(
		driver.value, [p.value for p in picks], kernels
	)
	assert counted == set(installed)


@pytest.mark.parametrize(
	('driver', 'picks', 'expected'),
	[
		(
			GfxDriver.Custom,
			[GfxPackage.Mesa, GfxPackage.VulkanMesaLayers],
			['mesa', 'vulkan-mesa-layers'],
		),
		# a headless box running CUDA picks a driver and never selects a
		# profile: no display server packages ride along with the driver
		(
			GfxDriver.IntelOpenSource,
			None,
			[p.value for p in GFX_PACKAGES[GfxDriver.IntelOpenSource]],
		),
	],
	ids=['custom', 'preset'],
)
def test_driver_installs_only_its_own_packages(
	driver: GfxDriver, picks: list[GfxPackage] | None, expected: list[str]
) -> None:
	installed: list[str] = []
	session = SimpleNamespace(
		kernels=['linux'], add_additional_packages=installed.extend
	)

	ProfileHandler().install_gfx_driver(session, driver, picks)  # type: ignore[arg-type]

	assert installed == expected
