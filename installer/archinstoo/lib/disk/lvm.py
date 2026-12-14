import json
import time
from pathlib import Path
from shutil import which
from typing import Literal, overload

from archinstoo.lib.command import SysCommand
from archinstoo.lib.exceptions import SysCallError
from archinstoo.lib.models.device import (
	LvmGroupInfo,
	LvmPVInfo,
	LvmVolume,
	LvmVolumeGroup,
	LvmVolumeInfo,
	SectorSize,
	Size,
	Unit,
)
from archinstoo.lib.output import debug

_InfoType = Literal['lv', 'vg', 'pvseg']


# lvs/vgs report nothing until a fresh volume settles: the only failure
# worth waiting out. Parse errors are bugs and surface as is
class _EmptyReportError(Exception):
	pass


def _lvm_info(
	cmd: str, info_type: _InfoType
) -> LvmVolumeInfo | LvmGroupInfo | LvmPVInfo | None:
	data = SysCommand(cmd).decode()

	debug(f'LVM info: {data}')

	reports = json.loads(data)

	for report in reports['report']:
		if len(report[info_type]) != 1:
			raise _EmptyReportError('Report does not contain any entry')

		entry = report[info_type][0]

		match info_type:
			case 'pvseg':
				return LvmPVInfo(
					pv_name=Path(entry['pv_name']),
					lv_name=entry['lv_name'],
					vg_name=entry['vg_name'],
				)
			case 'lv':
				return LvmVolumeInfo(
					lv_name=entry['lv_name'],
					vg_name=entry['vg_name'],
					lv_size=Size(
						int(entry['lv_size'][:-1]),
						Unit.B,
						SectorSize.default(),
					),
				)
			case 'vg':
				return LvmGroupInfo(
					vg_uuid=entry['vg_uuid'],
					vg_size=Size(
						int(entry['vg_size'][:-1]),
						Unit.B,
						SectorSize.default(),
					),
				)

	return None


@overload
def _lvm_info_with_retry(
	cmd: str, info_type: Literal['lv']
) -> LvmVolumeInfo | None: ...


@overload
def _lvm_info_with_retry(cmd: str, info_type: Literal['vg']) -> LvmGroupInfo | None: ...


@overload
def _lvm_info_with_retry(cmd: str, info_type: Literal['pvseg']) -> LvmPVInfo | None: ...


def _lvm_info_with_retry(
	cmd: str, info_type: _InfoType
) -> LvmVolumeInfo | LvmGroupInfo | LvmPVInfo | None:
	# Retry for up to 5 mins
	max_retries = 100
	for attempt in range(max_retries):
		try:
			return _lvm_info(cmd, info_type)
		except _EmptyReportError:
			if attempt < max_retries - 1:
				debug(
					'LVM info query failed (attempt '
					f'{attempt + 1}/{max_retries}), '
					'retrying in 3 seconds...'
				)
				time.sleep(3)

	debug(f'LVM info query failed after {max_retries} attempts')
	return None


def lvm_vol_info(vg_name: str, lv_name: str) -> LvmVolumeInfo | None:
	cmd = f'lvs --reportformat json --unit B -S vg_name={vg_name},lv_name={lv_name}'

	return _lvm_info_with_retry(cmd, 'lv')


def lvm_group_info(vg_name: str) -> LvmGroupInfo | None:
	cmd = (
		'vgs --reportformat json --unit B -o vg_name,vg_uuid,vg_size -S '
		f'vg_name={vg_name}'
	)

	return _lvm_info_with_retry(cmd, 'vg')


def lvm_pvseg_info(vg_name: str, lv_name: str) -> LvmPVInfo | None:
	cmd = (
		'pvs --segments -o+lv_name,vg_name -S '
		f'vg_name={vg_name},lv_name={lv_name} --reportformat json '
	)

	return _lvm_info_with_retry(cmd, 'pvseg')


def lvm_vol_change(vol: LvmVolume, activate: bool) -> None:
	active_flag = 'y' if activate else 'n'
	cmd = f'lvchange -a {active_flag} {vol.safe_dev_path}'

	debug(f'lvchange volume: {cmd}')
	SysCommand(cmd)


def lvm_deactivate_vg_on(pv_path: Path) -> None:
	# an active VG on a PV holds it open: a LUKS mapper under it won't close.
	# lvm2 is optional on an H2T host; without it no VG can be active
	if not which('pvs'):
		return
	try:
		out = SysCommand(f'pvs --noheadings -o vg_name {pv_path}')
	except SysCallError:
		return  # not a PV
	if vg_name := out.decode().strip():
		debug(f'Deactivating VG {vg_name} on {pv_path}')
		SysCommand(f'vgchange -an {vg_name}')


def lvm_import_vg(vg: LvmVolumeGroup) -> None:
	# Check if the VG is actually exported before trying to import it
	check_cmd = f'vgs --noheadings -o vg_exported {vg.name}'

	try:
		result = SysCommand(check_cmd)
		is_exported = result.decode().strip() == 'exported'
	except SysCallError:
		# VG might not exist yet, skip import
		debug(f'Volume group {vg.name} not found, skipping import')
		return

	if not is_exported:
		debug(
			f'Volume group {vg.name} is already active (not '
			'exported), skipping import'
		)
		return

	cmd = f'vgimport {vg.name}'
	debug(f'vgimport: {cmd}')
	SysCommand(cmd)
