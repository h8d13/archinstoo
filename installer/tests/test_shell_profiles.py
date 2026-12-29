# dms and noctalia are full shells (bar, launcher, notifications) on top of a
# compositor: two of them write the same compositor config and both start,
# so a desktop selection holds at most one. Compositors and DEs still stack.
import pytest

from archinstoo.lib.profile.profiles_handler import ProfileHandler


@pytest.mark.parametrize(
	('details', 'kept'),
	[
		(['dms', 'noctalia', 'sway'], ['dms', 'sway']),
		(['nwg-shell', 'dms'], ['nwg-shell']),
		(['noctalia', 'sway', 'niri'], ['noctalia', 'sway', 'niri']),
	],
	ids=['first of two', 'nwg-shell is one', 'single shell'],
)
def test_config_keeps_first_shell(details: list[str], kept: list[str]) -> None:
	# the menu hands its picks to the same one_shell()
	profile = ProfileHandler().parse_profile_config(
		{'main': 'desktop', 'details': details}
	)

	assert profile is not None
	assert [p.name for p in profile.current_selection] == kept
