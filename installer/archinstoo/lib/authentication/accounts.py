import re
from subprocess import CalledProcessError
from typing import TYPE_CHECKING, Final

from archinstoo.lib.authentication.crypt import hash_password
from archinstoo.lib.authentication.stash import clone_user_stash
from archinstoo.lib.chroot import chroot_prefix
from archinstoo.lib.command import run
from archinstoo.lib.exceptions import SysCallError
from archinstoo.lib.models.authentication import PrivilegeEscalation
from archinstoo.lib.models.users import User
from archinstoo.lib.output import debug, error, info, warn
from archinstoo.lib.utils.paths import LPath

if TYPE_CHECKING:
	from archinstoo.lib.installer import Installer

# on the running system; under a target, relative_to_root()
DOAS_CONF: Final = LPath('/etc/doas.conf')
SUDOERS_DIR: Final = LPath('/etc/sudoers.d')
# makepkg.conf as pacman ships it: sudo when installed, su otherwise
PACMAN_AUTH_UNSET: Final = '#PACMAN_AUTH=()'


# package groups (seat, docker) come from the package's sysusers config, so they
# exist only when it landed; skip otherwise so usermod can't abort the install
def add_to_group(installation: Installer, group: str, usernames: list[str]) -> None:
	group_lines = installation.target.joinpath('etc/group').read_text().splitlines()
	if not any(line.startswith(f'{group}:') for line in group_lines):
		debug(
			f'No {group} group on target, skipping membership '
			f'for {usernames}'
		)
		return
	for name in usernames:
		debug(f'Adding {name} to {group} group')
		installation.arch_chroot(['usermod', '-a', '-G', group, name])


class UserCreator:
	# One per create_users() call: create() drops the escalation when none of
	# these users could use it
	def __init__(
		self,
		installation: Installer,
		users: list[User],
		privilege_escalation: PrivilegeEscalation | None,
	) -> None:
		self.target = installation.target
		self._installation = installation
		self._users = users
		self._escalation = privilege_escalation

	def create(self) -> None:
		info(
			f'Creating {len(self._users)} user account(s): '
			f'{", ".join(u.username for u in self._users)}',
			step=True,
		)

		# an elevated user without a password could not use sudo/doas: no
		# package then, and no rules or makepkg override for it either. wheel
		# and su remain
		if self._escalation and not User.any_elevated(self._users):
			if any(user.elev for user in self._users):
				tool = self._escalation.value
				warn(
					'No elevated user has a password: '
					f'{tool} is not set up'
				)
			self._escalation = None

		# Install the privilege escalation package
		if self._escalation is not None:
			self._installation.pacman.strap(self._escalation.packages())

		self._configure_makepkg()

		for user in self._users:
			self._create_user(user)

	def _configure_makepkg(self) -> None:
		# makepkg tries sudo then su by default, only doas/run0 need an override
		if self._escalation is None:
			return

		auth_binary = {
			PrivilegeEscalation.Doas: 'doas',
			PrivilegeEscalation.Run0: 'run0',
		}.get(self._escalation)

		if auth_binary is None:
			debug(
				f'{self._escalation.value} uses makepkg default '
				'PACMAN_AUTH, nothing to set'
			)
			return

		makepkg_conf = self.target / 'etc/makepkg.conf'
		if not makepkg_conf.exists():
			warn(
				f'{makepkg_conf} missing, PACMAN_AUTH '
				f'not set for {auth_binary}'
			)
			return

		content = makepkg_conf.read_text()
		content = content.replace(
			PACMAN_AUTH_UNSET, f'PACMAN_AUTH=({auth_binary})'
		)
		makepkg_conf.write_text(content)
		debug(f'Set PACMAN_AUTH=({auth_binary}) in makepkg.conf')

	def _create_user(self, user: User) -> None:
		info(f'Creating user {user.username}')

		cmd = ['useradd', '-m']

		if user.elev:
			cmd += ['-G', 'wheel']

		cmd.append(user.username)

		self._installation.arch_chroot(cmd)

		set_user_password(self._installation, user)

		for group in user.groups:
			debug(f'Adding {user.username} to group {group}')
			self._installation.arch_chroot(
				['gpasswd', '-a', user.username, group]
			)

		if user.elev:
			match self._escalation:
				case PrivilegeEscalation.Sudo:
					self._enable_sudo(user)
				case PrivilegeEscalation.Doas:
					self._enable_doas(user)
				case PrivilegeEscalation.Run0 | None:
					# run0/su via wheel group, no extra config
					pass

		for stash_url in user.stash_urls:
			clone_user_stash(self._installation, user.username, stash_url)

	def _enable_sudo(self, user: User) -> None:
		info(f'Enabling sudo permissions for {user.username}')

		sudoers_dir = self.target / SUDOERS_DIR.relative_to_root()

		# Creates directory if not exists
		if not sudoers_dir.exists():
			sudoers_dir.mkdir(parents=True)
			# Guarantees sudoer confs directory recommended perms
			sudoers_dir.chmod(0o440)
			# Appends a reference to the sudoers file, because if we
			# are here sudoers.d did not exist yet
			with (self.target / 'etc/sudoers').open('a') as sudoers:
				sudoers.write(f'@includedir {SUDOERS_DIR}\n')

		# We count how many files are there already so we know which number to
		# prefix the file with
		num_of_rules_already = len(list(sudoers_dir.iterdir()))
		file_num_str = (
			f'{num_of_rules_already:02d}'  # We want 00_user1, 01_user2, etc
		)

		# Guarantees that username str does not contain invalid characters for a
		# linux file name: \ / : * ? " < > |
		safe_username_file_name = re.sub(
			r'(\\|\/|:|\*|\?|"|<|>|\|)', '', user.username
		)

		rule_file = sudoers_dir / f'{file_num_str}_{safe_username_file_name}'

		with rule_file.open('a') as sudoers:
			sudoers.write(f'{user.username} ALL=(ALL) ALL\n')

		# Guarantees sudoer conf file recommended perms
		rule_file.chmod(0o440)

	def _enable_doas(self, user: User) -> None:
		info(f'Enabling doas permissions for {user.username}')

		doas_conf = self.target / DOAS_CONF.relative_to_root()

		with doas_conf.open('a') as doas:
			doas.write(f'permit {user.username} as root\n')

		# doas.conf must be owned by root and not writable by others
		doas_conf.chmod(0o644)


def set_user_password(installation: Installer, user: User) -> bool:
	info(f'Setting password for {user.username}')

	if not user.password:
		debug('User password not set')
		return False

	enc_password = hash_password(user.password)
	input_data = f'{user.username}:{enc_password}'.encode()
	cmd = [*chroot_prefix(installation.target), 'chpasswd', '--encrypted']

	try:
		run(cmd, input_data=input_data)
		return True
	except CalledProcessError as err:
		debug(f'Error setting user password: {err}')
		return False


def lock_root_account(installation: Installer) -> bool:
	info('Locking root account')

	try:
		installation.arch_chroot('passwd -l root')
		return True
	except SysCallError as err:
		error(f'Failed to lock root account: {err}')
		return False
