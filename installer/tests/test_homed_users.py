from types import SimpleNamespace
from typing import TYPE_CHECKING

from archinstoo.lib.authentication import homed
from archinstoo.lib.models.users import Password, User

if TYPE_CHECKING:
	from pathlib import Path

	import pytest


def test_conversion_carries_the_account_over_and_hides_the_password(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	(tmp_path / 'etc').mkdir()
	(tmp_path / 'etc/passwd').write_text(
		'ada:x:1000:1000::/home/ada:/usr/bin/zsh\n'
		'bob:x:1001:1001::/home/bob:/usr/bin/bash\n'
	)
	(tmp_path / 'etc/group').write_text(
		'wheel:x:998:ada\nseat:x:966:bob,ada\nada:x:1000:\ngames:x:50:bob\n'
	)
	(tmp_path / 'home/ada').mkdir(parents=True)

	ran: list[tuple[list[str], dict[str, str] | None]] = []
	monkeypatch.setattr(
		homed,
		'run_with_bus',
		lambda *args, env=None: ran.append((args[3], env)),
	)
	chrooted: list[list[str]] = []
	enabled: list[str] = []
	installation = SimpleNamespace(
		target=tmp_path,
		arch_chroot=chrooted.append,
		enable_service=enabled.append,
	)

	homed.convert_to_homed(
		installation,  # type: ignore[arg-type]
		[
			User('ada', Password(plaintext='s3cret'), True, home_enc=True),
			User('bob', Password(plaintext='other'), False),
		],
	)

	# only ada, with what the install gave her rather than what the config said
	assert chrooted == [['userdel', 'ada']]
	[(create, env)] = ran
	assert '--shell=/usr/bin/zsh' in create
	assert '--member-of=wheel,seat' in create
	assert 's3cret' not in str(create)
	assert env == {'NEWPASSWORD': 's3cret'}
	assert not (tmp_path / 'home/ada.classic').exists()
	assert enabled == ['systemd-homed.service']


def test_config_password_is_read_and_never_saved() -> None:
	[user] = User.parse_arguments(
		[
			{
				'username': 'ada',
				'elev': False,
				'password': 's3cret',
				'home_enc': True,
			}
		]
	)

	assert user.home_enc
	assert user.plaintext == 's3cret'
	assert 's3cret' not in str(user.json())
