import textwrap
from pathlib import Path

from archinstoo.lib.output import TARGET_STATE_DIR, log, logger, warn


def report_outcome(target: Path, base_done: bool) -> None:
	# a crash never gets here: the top level prints the traceback, bug report
	# url and log path for those
	if not base_done:
		warn('The base system was not installed before leaving the installer')
		warn(f'Detailed error logs can be found at: {logger.host_directory}')
		return

	closing = (
		'Changes are live on the running system.'
		if target == Path('/')
		else 'You may reboot when ready.'
	)
	log(
		textwrap.dedent(f"""\
			Installation completed without any errors.
			Log files available at {logger.host_directory}
			and in target {TARGET_STATE_DIR}.
			{closing}
		"""),
		fg='green',
	)
