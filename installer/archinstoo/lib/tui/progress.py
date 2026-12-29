import contextlib
import curses
import sys
import time
from collections import deque
from typing import TYPE_CHECKING, ClassVar, Self

from archinstoo.lib.output import info, logger, set_sink
from archinstoo.lib.tui.curses_menu import Tui, style_attr
from archinstoo.lib.tui.types import STYLE, Chars

if TYPE_CHECKING:
	from collections.abc import Callable, Generator, Sequence
	from types import TracebackType

	type Step = tuple[str, Callable[[], object]]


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


class ProgressBar:
	# from https://github.com/h8d13/pynurses. Stands in for stdout while it is
	# up: what the install prints becomes the line under the bar
	_active: ClassVar[Self | None] = None

	def __init__(self, labels: Sequence[str]) -> None:
		self._labels = labels
		self._done = 0
		self._start = time.monotonic()
		self._drawn = 0.0
		self._partial = ''
		self._tail: deque[str] = deque(maxlen=20)
		self._tui = Tui()
		self._redirect = contextlib.redirect_stdout(self)

	def __enter__(self) -> Self:
		self.open()
		ProgressBar._active = self
		return self

	def __exit__(
		self,
		exc_type: type[BaseException] | None,
		exc_value: BaseException | None,
		traceback: TracebackType | None,
	) -> None:
		ProgressBar._active = None
		self.close()
		if exc_type is not None:
			self.print_tail()

	def open(self) -> None:
		self._tui.__enter__()
		# log lines through stdout too, not onto the curses screen
		set_sink()
		self._redirect.__enter__()
		self._draw()

	def close(self) -> None:
		self._redirect.__exit__(None, None, None)
		self._tui.stop()

	def print_tail(self) -> None:
		print('\n'.join(self._tail), flush=True)

	@classmethod
	@contextlib.contextmanager
	def suspended(cls) -> Generator[None]:
		# the plain terminal back, for a prompt or a shell mid-install
		if (bar := cls._active) is None:
			yield
			return
		bar.close()
		bar.print_tail()
		try:
			yield
		finally:
			bar.open()

	def advance(self) -> None:
		self._done += 1
		self._draw()

	def isatty(self) -> bool:
		return False

	def flush(self) -> None:
		pass

	def write(self, text: str) -> int:
		# a \r redraws its line: only the last frame of each counts
		*lines, self._partial = (
			line.rstrip('\r').rpartition('\r')[2]
			for line in (self._partial + text).split('\n')
		)
		self._tail.extend(line for line in lines if line.strip())
		# pacman redraws its bars far faster than anyone reads
		if time.monotonic() - self._drawn > 0.1:
			self._draw()
		return len(text)

	def _draw(self) -> None:
		self._drawn = time.monotonic()
		# a window too small for it is no reason to stop an install
		with contextlib.suppress(curses.error):
			self._paint()

	def _paint(self) -> None:
		max_y, max_x = Tui.t().max_yx
		width = min(76, max_x)
		inner = width - 4
		total = len(self._labels)
		label = self._labels[min(self._done, total - 1)]
		elapsed = int(self._drawn - self._start)
		title = (
			f' {100 * self._done // total}% {self._done}/{total} '
			f'{elapsed // 60}:{elapsed % 60:02} '
		)
		last = self._partial.strip() or (self._tail[-1] if self._tail else '')
		detail = ''.join(c for c in last if c.isprintable())

		accent = style_attr(STYLE.CURSOR_STYLE)
		top = (max_y - 5) // 2
		logo_width = max(map(len, _LOGO))
		if top > len(_LOGO) and max_x > logo_width:
			logo = curses.newwin(
				len(_LOGO),
				logo_width + 1,
				top - len(_LOGO) - 1,
				(max_x - logo_width) // 2,
			)
			for row, line in enumerate(_LOGO):
				logo.addstr(row, 0, line, accent)
			logo.refresh()

		win = curses.newwin(5, width, top, (max_x - width) // 2)
		win.bkgd(' ', style_attr(STYLE.NORMAL))
		win.box()
		win.addstr(0, 2, title)
		win.addstr(
			1,
			2,
			Chars.Block * (inner * self._done // total),
			accent,
		)
		win.addstr(2, 2, label[:inner])
		win.addstr(3, 2, detail[:inner], curses.A_DIM)
		win.refresh()


def _can_draw() -> bool:
	if not sys.stdout.isatty():
		return False
	try:
		curses.setupterm()
	except curses.error:
		return False
	# move and hide the cursor: a dumb terminal has neither
	return all(curses.tigetstr(cap) for cap in ('cup', 'civis'))


def run_steps(steps: Sequence[Step], pretty: bool) -> None:
	if not pretty or not _can_draw():
		for _label, run in steps:
			run()
		return

	with ProgressBar([label for label, _run in steps]) as bar:
		for _label, run in steps:
			run()
			bar.advance()
	info(f'Install log: {logger.host_path}')
