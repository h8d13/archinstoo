import contextlib
import os
import re
import shutil
import sys
from typing import Any, Self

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
# pacman's line per package it unpacks
_INSTALLING = re.compile(r'installing (\S+)\.\.\.')


class LogBox:
	# the install log, scrolling between two rules under the logo. The terminal
	# does it (scroll region), so output and prompts are left as they are. The
	# bottom rule fills up as `packages` go by in the log
	def __init__(self, enabled: bool, packages: set[str]) -> None:
		self._open = (
			enabled
			and sys.stdout.isatty()
			and os.environ.get('TERM', 'dumb') != 'dumb'
		)
		self._cols, self._rows = shutil.get_terminal_size()
		self._total = len(packages)
		self._left = set(packages)
		self._line = ''
		self._out = sys.stdout
		self._redirect = contextlib.redirect_stdout(self)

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
				f'{rule}\033[0m{self._bottom()}',
				f'\033[{top};{self._rows - 1}r\033[{top};1H',
				sep='',
				end='',
				flush=True,
			)
			self._redirect.__enter__()
		return self

	def __exit__(self, *_: object) -> None:
		self.close()

	def close(self) -> None:
		if self._open:
			self._open = False
			self._redirect.__exit__(None, None, None)
			print(f'\033[r\033[{self._rows};1H', flush=True)

	def __getattr__(self, name: str) -> Any:  # noqa: ANN401 - the real stdout's
		return getattr(self._out, name)

	def write(self, text: str) -> int:
		self._out.write(text)
		*lines, self._line = (self._line + text).split('\n')
		seen = {m[1] for line in lines if (m := _INSTALLING.search(line))}
		if seen & self._left:
			self._left -= seen
			# back to where the log was: save and restore the cursor
			self._out.write(f'\0337{self._bottom()}\0338')
		return len(text)

	def _bottom(self) -> str:
		done = self._total - len(self._left)
		count = f' {done}/{self._total} ' if self._total else ''
		width = self._cols - len(count)
		filled = width * done // self._total if self._total else 0
		bar = '━' * filled + '─' * (width - filled)
		return f'\033[{self._rows};1H\033[36m{count}{bar}\033[0m'
