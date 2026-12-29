# FirmwareVendor is hand kept: fail when Arch splits linux-firmware further
# (amd, ti) or moves a vendor between depends and optdepends. Needs a synced
# pacman db, run from the repo root with installer/ on PYTHONPATH.
import os
import subprocess
import sys

from archinstoo.lib.models.firmware import FIRMWARE_OPTDEPS, FirmwareVendor


def _si_field(text: str, key: str) -> set[str]:
	# 'Key   : a  b', continuation lines indented, optdeps as 'name: description'
	values: set[str] = set()
	current = ''
	for line in text.splitlines():
		head, sep, rest = line.partition(' : ')
		if sep and not line.startswith(' '):
			current = head.strip()
		if current == key:
			values.update(
				token.rstrip(':')
				for token in (rest if sep else line).split()
			)
	return {v for v in values if v.startswith('linux-firmware-')}


def main() -> int:
	# C locale: the field labels are translated otherwise
	out = subprocess.run(
		['pacman', '-Si', 'linux-firmware'],  # noqa: S607 - pacman from $PATH
		stdout=subprocess.PIPE,
		text=True,
		check=True,
		env={**os.environ, 'LC_ALL': 'C'},
	).stdout
	optdeps = _si_field(out, 'Optional Deps')
	split = (_si_field(out, 'Depends On') | optdeps) - {'linux-firmware-whence'}

	drift = {
		'FirmwareVendor': {v.value for v in FirmwareVendor} ^ split,
		'FIRMWARE_OPTDEPS': {v.value for v in FIRMWARE_OPTDEPS} ^ optdeps,
	}
	for name, packages in drift.items():
		if packages:
			print(f'{name} differs from Arch: {" ".join(sorted(packages))}')
	return 1 if any(drift.values()) else 0


if __name__ == '__main__':
	sys.exit(main())
