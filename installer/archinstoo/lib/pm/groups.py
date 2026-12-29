# pacman group membership.
#
# Unlike its siblings here this module talks to pacman through plain subprocess
# and imports nothing from the package: nvchecker/NVGEN loads it BY PATH so the
# tooling and the count script expand groups identically. Adding an
# `archinstoo.lib` import breaks that load (tests/test_schema.py pins it).

import subprocess
import sys


def parse(text: str) -> dict[str, set[str]]:
	# `pacman -Sgg` output: one `<group> <member>` pair per line
	groups: dict[str, set[str]] = {}
	for line in text.splitlines():
		parts = line.split()
		if len(parts) == 2:
			groups.setdefault(parts[0], set()).add(parts[1])
	return groups


def sync() -> dict[str, set[str]]:
	# group -> members
	proc = subprocess.run(
		# not sync/*.db: a disabled but present db would add members pacman
		# never installs
		['pacman', '-Sgg'],  # noqa: S607 - pacman from $PATH
		capture_output=True,
		text=True,
		check=False,
	)
	if proc.returncode != 0:
		print(
			f'warning: pacman -Sgg failed: {proc.stderr.strip()}',
			file=sys.stderr,
		)
		return {}
	return parse(proc.stdout)


def expand(pkgs: set[str]) -> set[str]:
	# Several schema entries (mate, xfce4, xfce4-goodies, lxqt, deepin, cosmic,
	# budgie) are pacman GROUPS, which pacstrap installs as their members but
	# pactree reports as unknown: left unexpanded a group resolves
	# to nothing, silently dropping its members and their whole closure from the
	# estimate. Names that aren't groups pass through untouched.
	groups = sync()
	expanded: set[str] = set()
	for pkg in pkgs:
		expanded.update(groups.get(pkg, {pkg}))
	return expanded
