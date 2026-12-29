# archinstoo documents with short inline `# why` comments rather than
# docstrings. No linter has a rule for the absence of one: all 42 of ruff's
# docstring rules require or format them, and PYI021 is stub-files only.
import ast
import sys
from pathlib import Path


def docstrings(path: Path) -> list[int]:
	scopes = ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
	return [
		node.body[0].lineno
		for node in ast.walk(ast.parse(path.read_text()))
		if isinstance(node, scopes) and ast.get_docstring(node)
	]


def main() -> int:
	found = [
		f'{arg}:{line}'
		for arg in sys.argv[1:]
		for line in docstrings(Path(arg))
	]
	for where in found:
		print(f'{where}: use a `# why` comment instead of a docstring')
	return 1 if found else 0


if __name__ == '__main__':
	sys.exit(main())
