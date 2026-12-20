import shutil
from typing import TYPE_CHECKING

from archinstoo.lib.chroot import run_with_bus
from archinstoo.lib.output import info

if TYPE_CHECKING:
	from pathlib import Path

	from archinstoo.lib.installer import Installer
	from archinstoo.lib.models.users import User

# plain users become homed ones last, once every step has written their home:
# homectl only creates through a running systemd-homed, and a home it holds
# is locked to the rest of the install


def _account(target: Path, name: str) -> tuple[str, list[str]]:
	# as the install left them: profiles add groups, chsh sets the shell
	passwd = (target / 'etc/passwd').read_text().splitlines()
	shell = next(
		line.split(':')[6] for line in passwd if line.startswith(f'{name}:')
	)
	groups = [
		fields[0]
		for line in (target / 'etc/group').read_text().splitlines()
		if name in (fields := line.split(':'))[3].split(',')
	]
	return shell, groups


def _convert(installation: Installer, user: User) -> None:
	target = installation.target
	name = user.username
	shell, groups = _account(target, name)

	# homed refuses a name /etc/passwd still has, and wants its home path
	classic = target / 'home' / f'{name}.classic'
	(target / 'home' / name).rename(classic)
	installation.arch_chroot(['userdel', name])

	# the unit's StateDirectory= and CacheDirectory=
	for state in ('var/lib/systemd/home', 'var/cache/systemd/home'):
		(target / state).mkdir(parents=True, exist_ok=True)

	create = [
		'homectl',
		'create',
		name,
		'--storage=luks',
		f'--shell={shell}',
		# what the install wrote, copied in and owned by the new uid
		f'--skel=/home/{classic.name}',
		# the menu already rated the password
		'--enforce-password-policy=no',
	]
	if groups:
		create.append(f'--member-of={",".join(groups)}')

	run_with_bus(
		target,
		'/usr/lib/systemd/systemd-homed',
		'org.freedesktop.home1',
		create,
		env={'NEWPASSWORD': user.plaintext},
	)
	shutil.rmtree(classic)


def convert_to_homed(installation: Installer, users: list[User]) -> None:
	homed = [user for user in users if user.home_enc]
	for user in homed:
		info(f'Moving {user.username} to an encrypted home (systemd-homed)')
		_convert(installation, user)

	if homed:
		installation.enable_service('systemd-homed.service')
