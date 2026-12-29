# hibernation needs a swap file on the root filesystem
import os
from contextlib import nullcontext
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from archinstoo.lib import hardware
from archinstoo.lib.kernel import swap
from archinstoo.lib.kernel.zram import setup_zram
from archinstoo.lib.models.swap import ZramAlgorithm

if TYPE_CHECKING:
	from pathlib import Path

PAGE = os.sysconf('SC_PAGE_SIZE')
FILEFRAG = """\
Filesystem type is: ef53
File size of /swapfile is 4294967296 (1048576 blocks of 4096 bytes)
 ext:     logical_offset:        physical_offset: length:   expected: flags:
   0:        0..   32767:      38912..     71679:  32768:
   1:    32768..   65535:      71680..    104447:  32768:
"""
MAP_SWAPFILE = 'inspect-internal map-swapfile -r /swap/swapfile'
EXT4 = ['mkswap -U clear --size 4G --file {target}/swapfile']
# @swap beside @, so a root restore does not leave it behind
BTRFS = [
	'mount -o subvolid=5 UUID=root-uuid {target}/top',
	'btrfs subvolume create {target}/top/@swap',
	'umount {target}/top',
	'mount -o subvol=@swap UUID=root-uuid {target}/swap',
	'chroot btrfs filesystem mkswapfile --size 4g --uuid clear /swap/swapfile',
]


@pytest.mark.parametrize(
	('fs_type', 'uefi', 'commands', 'swapfile', 'offset'),
	[
		('ext4', True, EXT4, '/swapfile', None),
		('btrfs', True, BTRFS, '/swap/swapfile', None),
		# no HibernateLocation EFI variable: the kernel has to be told
		(
			'ext4',
			False,
			[*EXT4, f'chroot filefrag -b{PAGE} -v /swapfile'],
			'/swapfile',
			'38912',
		),
		(
			'btrfs',
			False,
			[
				*BTRFS,
				f'chroot btrfs {MAP_SWAPFILE}',
			],
			'/swap/swapfile',
			'533760',
		),
	],
)
def test_swapfile(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	fs_type: str,
	uefi: bool,
	commands: list[str],
	swapfile: str,
	offset: str | None,
) -> None:
	ran: list[str] = []

	def chroot(cmd: list[str]) -> str:
		ran.append(' '.join(['chroot', *cmd]))
		return {'filefrag': FILEFRAG, 'btrfs': '533760\n'}[cmd[0]]

	monkeypatch.setattr(swap, 'SysCommand', lambda cmd: ran.append(' '.join(cmd)))
	monkeypatch.setattr(
		swap, 'TemporaryDirectory', lambda: nullcontext(f'{tmp_path}/top')
	)
	monkeypatch.setattr(
		swap, 'mounted_at', lambda _: {'fstype': fs_type, 'uuid': 'root-uuid'}
	)
	monkeypatch.setattr(hardware.SysInfo, 'has_uefi', staticmethod(lambda: uefi))
	installation = SimpleNamespace(target=tmp_path, arch_chroot=chroot)

	fstab_entry, params = swap.setup_swapfile(installation, 4)  # type: ignore[arg-type]

	assert ran == [cmd.format(target=tmp_path) for cmd in commands]
	assert fstab_entry == f'{swapfile}\tnone\tswap\tdefaults\t0\t0'
	assert params == (
		['resume=UUID=root-uuid', f'resume_offset={offset}'] if offset else []
	)


@pytest.mark.parametrize(
	('algo', 'recomp', 'line'),
	[
		(ZramAlgorithm.Default, None, ''),
		(ZramAlgorithm.ZSTD, None, 'compression-algorithm = zstd\n'),
		(
			ZramAlgorithm.LZ4,
			ZramAlgorithm.ZSTD,
			'compression-algorithm = lz4 zstd (type=idle)\n',
		),
	],
)
def test_zram_generator_conf(
	tmp_path: Path, algo: ZramAlgorithm, recomp: ZramAlgorithm | None, line: str
) -> None:
	(tmp_path / 'etc/systemd').mkdir(parents=True)
	enabled: list[str] = []
	installation = SimpleNamespace(
		target=tmp_path,
		pacman=SimpleNamespace(strap=lambda _: None),
		enable_service=enabled.append,
	)

	setup_zram(installation, algo, recomp)  # type: ignore[arg-type]

	conf = (tmp_path / 'etc/systemd/zram-generator.conf').read_text()
	assert conf == f'[zram0]\nzram-size = ram / 2\n{line}'
	assert enabled == ['systemd-zram-setup@zram0']
