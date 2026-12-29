import pytest

from archinstoo.lib.kernel import selectors
from archinstoo.lib.models.sysctl import SysctlConfiguration

SAVED = SysctlConfiguration(entries=('vm.swappiness = 10',))


@pytest.mark.parametrize(
	('answers', 'preset', 'expected', 'edited'),
	[
		# No and No: nothing to edit
		([False, False], SysctlConfiguration(), SysctlConfiguration(), False),
		([True, False], None, SysctlConfiguration(optimized=True), False),
		([False, True], None, SysctlConfiguration(entries=('a = 1',)), True),
		# No drops saved entries, Esc keeps them
		([False, False], SAVED, SysctlConfiguration(), False),
		([None], SAVED, SAVED, False),
		([False, None], SAVED, SAVED, False),
	],
)
def test_editor_opens_only_for_custom_entries(
	monkeypatch: pytest.MonkeyPatch,
	answers: list[bool | None],
	preset: SysctlConfiguration | None,
	expected: SysctlConfiguration,
	edited: bool,
) -> None:
	opened: list[str] = []

	def edit(preset: str, **_: str) -> str:
		opened.append(preset)
		return 'a = 1\n'

	replies = iter(answers)
	monkeypatch.setattr(selectors, 'prompt_yes_no', lambda *_, **__: next(replies))
	monkeypatch.setattr(selectors, 'edit_content', edit)

	assert selectors.select_sysctl(preset) == expected
	assert bool(opened) == edited
