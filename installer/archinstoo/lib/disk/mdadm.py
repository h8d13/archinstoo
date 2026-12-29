from typing import TYPE_CHECKING

from archinstoo.lib.command import SysCommand
from archinstoo.lib.exceptions import SysCallError
from archinstoo.lib.output import debug, info, warn

if TYPE_CHECKING:
	from pathlib import Path


def scan_arrays() -> str:
	try:
		return (
			SysCommand(['mdadm', '--detail', '--scan'])
			# not decode(): mdadm reads the pty's CR as part of the UUID
			.output()
			.decode('utf-8', errors='backslashreplace')
		)
	except SysCallError as err:
		debug(f'mdadm --detail --scan failed: {err}')
		return ''


def write_mdadm_conf(target: Path) -> None:
	# arrays not named here come back as /dev/md127
	arrays = scan_arrays()

	if not arrays:
		warn('Could not scan md arrays, leaving mdadm.conf alone')
		return

	if not arrays.endswith('\n'):
		arrays += '\n'

	conf_path = target / 'etc' / 'mdadm.conf'
	# append: the packaged file documents the rest
	with conf_path.open('a') as conf:
		# MAILADDR: mdmonitor.service fails without it or PROGRAM
		conf.write(f'\n{arrays}MAILADDR root\n')

	info(f'Added {len(arrays.splitlines())} array(s) and MAILADDR to {conf_path}')
