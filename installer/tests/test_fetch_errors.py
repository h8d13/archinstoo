# Failed fetches raise FetchError, so callers falling back on a dead network
# do not also swallow unrelated ValueErrors. The lvm retry waits out a report
# that is still empty, and lets a malformed one surface instead of looping.

import json
from typing import TYPE_CHECKING
from urllib.error import URLError

import pytest

from archinstoo.lib.disk import lvm
from archinstoo.lib.exceptions import FetchError
from archinstoo.lib.models.device import Unit
from archinstoo.lib.utils import net

if TYPE_CHECKING:
	from pathlib import Path


def _unreachable(*_: object, **__: object) -> None:
	raise URLError('no route to host')


def test_unreachable_is_fetch_error(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setattr(net, 'urlopen', _unreachable)

	with pytest.raises(FetchError):
		net.fetch_data_from_url('https://example.org')
	with pytest.raises(FetchError):
		net.download_file_from_url('https://example.org/pkg', tmp_path / 'pkg')


def test_non_http_scheme_is_fetch_error(tmp_path: Path) -> None:
	# readable, so only the scheme can refuse it
	(tmp_path / 'local').write_text('secret')
	with pytest.raises(FetchError, match='non-http'):
		net.fetch_data_from_url((tmp_path / 'local').as_uri())


class _Report:
	def __init__(self, lv: list[dict[str, str]]) -> None:
		self._data = json.dumps({'report': [{'lv': lv}]})

	def decode(self) -> str:
		return self._data


def _lvs(
	monkeypatch: pytest.MonkeyPatch, *reports: list[dict[str, str]]
) -> list[float]:
	sleeps: list[float] = []
	pending = [_Report(lv) for lv in reports]
	monkeypatch.setattr(lvm, 'SysCommand', lambda _: pending.pop(0))
	monkeypatch.setattr('time.sleep', sleeps.append)
	return sleeps


def test_lvm_waits_for_the_volume_to_show(monkeypatch: pytest.MonkeyPatch) -> None:
	volume = {'lv_name': 'root', 'vg_name': 'vg', 'lv_size': '1073741824B'}
	sleeps = _lvs(monkeypatch, [], [], [volume])

	info = lvm.lvm_vol_info('vg', 'root')

	assert info is not None
	assert info.lv_size.convert(Unit.GiB).value == 1
	assert len(sleeps) == 2


def test_lvm_malformed_report_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
	sleeps = _lvs(
		monkeypatch,
		[{'lv_name': 'root', 'vg_name': 'vg', 'lv_size': 'garbage'}],
	)

	with pytest.raises(ValueError, match='invalid literal'):
		lvm.lvm_vol_info('vg', 'root')
	assert not sleeps
