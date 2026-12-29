import os
import shutil
import sys
from typing import Self

_LOGO = r"""
  /$$$$$$   /$$$$$$
 /$$__  $$ /$$__  $$
| $$  \ $$|__/  \ $$
| $$$$$$$$  /$$$$$$/
| $$__  $$ /$$____/
| $$  | $$| $$
| $$  | $$| $$$$$$$$
|__/  |__/|________/
""".strip('\n').splitlines()
# log lines worth keeping on screen before the logo has to go
_MIN_ROWS = 10


class LogBox:
	# the install log, scrolling between two rules under the logo. The terminal
	# does it (scroll region), so output and prompts are left as they are
	def __init__(self, enabled: bool) -> None:
		self._open = (
			enabled
			and sys.stdout.isatty()
			and os.environ.get('TERM', 'dumb') != 'dumb'
		)
		self._cols, self._rows = shutil.get_terminal_size()

	def __enter__(self) -> Self:
		if self._open:
			fits = self._rows >= len(_LOGO) + _MIN_ROWS + 3
			logo = [*_LOGO, ''] if fits else []
			pad = ' ' * ((self._cols - max(map(len, _LOGO))) // 2)
			rule = '─' * self._cols
			top = len(logo) + 2
			print(
				'\033[2J\033[H\033[36m',
				*(f'{pad}{line}\r\n' for line in logo),
				f'{rule}\033[{self._rows};1H{rule}\033[0m',
				f'\033[{top};{self._rows - 1}r\033[{top};1H',
				sep='',
				end='',
				flush=True,
			)
		return self

	def __exit__(self, *_: object) -> None:
		self.close()

	def close(self) -> None:
		if self._open:
			self._open = False
			print(f'\033[r\033[{self._rows};1H', flush=True)
