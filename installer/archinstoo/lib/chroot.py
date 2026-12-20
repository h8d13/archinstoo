import os
import shlex
import signal
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from archinstoo.lib.command import SysCommand, run
from archinstoo.lib.exceptions import SysCallError
from archinstoo.lib.output import debug, info, warn
from archinstoo.lib.utils.host import Host
from archinstoo.lib.utils.paths import LPath

if TYPE_CHECKING:
	from subprocess import CompletedProcess

	from archinstoo.lib.installer import Installer

# running commands inside the mounted target; a target at / runs them on
# the host as is

# su - resets the environment; proxies set for the install must still reach
# git/curl in AUR builds
KEEP_ENV = (
	'http_proxy',
	'https_proxy',
	'no_proxy',
	'HTTP_PROXY',
	'HTTPS_PROXY',
	'NO_PROXY',
)


def chroot_prefix(target: Path, systemd_mode: bool = False) -> list[str]:
	# plain chroot(1) inherits our environment (proxies); -S goes through
	# systemd-run + setpriv --reset-env, which drops it but gives systemd
	# tools the real system view (bootctl resolves the ESP for NVRAM).
	# -S needs a booted systemd outside any chroot: never the bootstrap root
	prefix = ['arch-chroot']
	if systemd_mode and Host.has_systemd():
		prefix.append('-S')
	prefix.append(str(target))
	return prefix


def su_prefix(run_as: str) -> list[str]:
	return ['su', '-w', ','.join(KEEP_ENV), '-', run_as, '-c']


def run_in_target(
	target: Path,
	cmd: str | list[str],
	run_as: str | None = None,
	peek_output: bool = False,
	env: dict[str, str] | None = None,
	systemd_mode: bool = False,
) -> SysCommand | CompletedProcess[bytes]:
	on_host = target == Path('/')

	# argv list form avoids shell injection when arguments come from
	# user or config input
	if isinstance(cmd, list):
		if run_as:
			cmd = [*su_prefix(run_as), shlex.join(cmd)]
		argv = cmd if on_host else [*chroot_prefix(target, systemd_mode), *cmd]
		# env: secrets (NEWPIN) stay off argv and out of cmd_history
		return run(argv, env=env)

	if run_as:
		cmd = f'{shlex.join(su_prefix(run_as))} {shlex.quote(cmd)}'
	if not on_host:
		cmd = f'{" ".join(chroot_prefix(target, systemd_mode))} {cmd}'
	return SysCommand(cmd, peek_output=peek_output)


# a system bus and one daemon inside the target, for a tool that only talks
# D-Bus (homectl). $1: target, $2: daemon, $3: its bus name, then the command
# rbind: a daemon that reads its paths back from /proc gets them as the host
# sees them, the target bound over itself has those too
# tmpfs: arch-chroot binds the host's /run, the sockets would replace its own
# /run/systemd/system: sd-bus clients refuse to run without it
# busctl list, not a call: one made before the daemon owns its name has dbus
# activate a second one and the first fails
_BUS = """
set -e
wait_for() {
	for _ in $(seq 100); do
		"$@" && return
		sleep 0.1
	done
	return 1
}
on_bus() {
	busctl list --acquired --no-legend | grep -q "^$1 "
}
mount --rbind / "$1"
mkdir -p /run/dbus /run/systemd
mount -t tmpfs tmpfs /run/dbus
mount -t tmpfs tmpfs /run/systemd
mkdir /run/systemd/system
dbus-daemon --system --nofork --nopidfile &
wait_for test -S /run/dbus/system_bus_socket
"$2" &
wait_for on_bus "$3"
shift 3
"$@"
"""


def run_with_bus(
	target: Path,
	daemon: str,
	bus_name: str,
	cmd: list[str],
	env: dict[str, str] | None = None,
) -> None:
	# where the rbind lands; the mount itself ends with the call, as do the
	# bus and the daemon with its pid namespace
	inner = target / target.relative_to('/')
	made = [path for path in (inner, *inner.parents) if not path.exists()]
	inner.mkdir(parents=True, exist_ok=True)
	try:
		run(
			[
				'unshare',
				'--mount',
				*chroot_prefix(target),
				'bash',
				'-c',
				_BUS,
				'bus',
				str(target),
				daemon,
				bus_name,
				*cmd,
			],
			# secrets stay off argv and out of cmd_history
			env=env,
		)
	finally:
		for path in made:
			path.rmdir()


def run_attached(target: Path, cmd: list[str]) -> int:
	# console inherited like drop_to_shell, for interactive prompts (FIDO2
	# PIN/touch). Plain chroot, not -S: systemd-run detaches stdio from it
	argv = cmd if target == Path('/') else [*chroot_prefix(target), *cmd]
	return subprocess.run(argv, check=False).returncode  # noqa: S603 - project-controlled argv


def drop_to_shell(target: Path) -> None:
	# inherit this console rather than run under SysCommand's pty: that one
	# captures output but never feeds our stdin back in, so the shell would
	# sit there taking no input
	proc = subprocess.run(['arch-chroot', str(target)], check=False)  # noqa: S603,S607 - fixed argv, arch-chroot from $PATH
	if proc.returncode:
		# non-zero is normal: it carries out whatever the user last ran
		debug(f'arch-chroot exited {proc.returncode}')
	_reclaim_tty()


def _reclaim_tty() -> None:
	# the shell took the terminal for its job control and, from inside
	# arch-chroot's pid namespace, cannot name our group to hand it back.
	# Left in the background, our next prompt would stop us with SIGTTOU
	previous = signal.signal(signal.SIGTTOU, signal.SIG_IGN)
	try:
		os.tcsetpgrp(sys.stdin.fileno(), os.getpgrp())
	except OSError, ValueError:
		# no terminal on stdin: nothing was taken
		pass
	finally:
		signal.signal(signal.SIGTTOU, previous)


def chown_tree(installation: Installer, username: str, path: str) -> None:
	# installer writes into $HOME as root; hand the tree back before first login
	debug(f'chown -R {username}:{username} {path}')
	installation.arch_chroot(['chown', '-R', f'{username}:{username}', path])


def run_custom_user_commands(installation: Installer, commands: list[str]) -> None:
	for index, command in enumerate(commands):
		script_path = LPath(f'/var/tmp/user-command.{index}.sh')  # noqa: S108 - path inside install target, not host /tmp
		chroot_path = installation.target / script_path.relative_to_root()

		# Do not throw error instead warn
		info(f'Executing custom command "{command}" ...')
		chroot_path.write_text(command)

		try:
			installation.arch_chroot(f'bash {script_path}')
		except SysCallError as e:
			warn(f'Custom command "{command}" failed: {e}')
		finally:
			chroot_path.unlink()
