# `--script X` imports archinstoo.scripts.X for its side effects. A missing
# script is a usage error (exit 1 with a hint). A missing import *inside* a
# script used to be swallowed by the same handler: exit 0, nothing run.

from unittest import mock

import pytest

from archinstoo.lib import script_runner


def _missing(name: str) -> ModuleNotFoundError:
	return ModuleNotFoundError(f'No module named {name!r}', name=name)


@pytest.mark.parametrize(
	('script', 'missing'),
	[('guided', 'yaml'), ('dev.vm', 'archinstoo.scripts.other')],
)
def test_missing_import_inside_script_propagates(script: str, missing: str) -> None:
	with (
		mock.patch('importlib.import_module', side_effect=_missing(missing)),
		pytest.raises(ModuleNotFoundError, match=missing),
	):
		script_runner._run_script(script)


def test_nested_script_resolves_to_subpackage() -> None:
	with mock.patch('importlib.import_module') as import_module:
		script_runner._run_script('dev.vm')
	import_module.assert_called_once_with('archinstoo.scripts.dev.vm')


@pytest.mark.parametrize(
	('script', 'missing'),
	[
		('nope', 'archinstoo.scripts.nope'),
		('dev.vm', 'archinstoo.scripts.dev'),
		('dev.vm', 'archinstoo.scripts.dev.vm'),
	],
)
def test_missing_script_or_namespace_exits_with_hint(script: str, missing: str) -> None:
	with (
		mock.patch('importlib.import_module', side_effect=_missing(missing)),
		pytest.raises(SystemExit) as exc,
	):
		script_runner._run_script(script)
	assert exc.value.code == 1


@pytest.mark.parametrize(
	'script', ['', '.', 'dev/', 'dev/vm', '../guided', 'dev..vm', 'my-script']
)
def test_malformed_name_exits_with_hint(script: str) -> None:
	with (
		mock.patch('importlib.import_module') as import_module,
		pytest.raises(SystemExit) as exc,
	):
		script_runner._run_script(script)
	assert exc.value.code == 1
	import_module.assert_not_called()


@pytest.mark.parametrize('script', ['guided', 'list', 'dev.vm'])
def test_check_script_finds_real_scripts(script: str) -> None:
	with mock.patch('importlib.import_module') as import_module:
		script_runner._check_script(script)
	# found by spec alone: importing would run it
	import_module.assert_not_called()


@pytest.mark.parametrize('script', ['nope', 'dev.nope', 'nope.vm', 'dev', 'dev/vm'])
def test_check_script_rejects_missing_names(script: str) -> None:
	with pytest.raises(SystemExit) as exc:
		script_runner._check_script(script)
	assert exc.value.code == 1
