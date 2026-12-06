"""faildex gate `message-keys`: every message key is in both the English and the Korean table.

Reads `EN = {...}` and `KO = {...}` of src/faildex/i18n.py without importing faildex (the
gate runs with any Python 3, outside the project's environment) and compares their keys.
Changes nothing; exit 0 passes, exit 1 lists the keys one table lacks.
"""

import ast
import sys
from pathlib import Path

TABLES = ("EN", "KO")


def keys(tree: ast.Module) -> dict[str, set[str]]:
    found = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in TABLES:
                    found[target.id] = {
                        k.value for k in node.value.keys
                        if isinstance(k, ast.Constant) and isinstance(k.value, str)
                    }
    return found


def main() -> int:
    source = Path("src/faildex/i18n.py").read_text(encoding="utf-8")
    found = keys(ast.parse(source))
    missing = [name for name in TABLES if name not in found]
    if missing:
        print(f"error: src/faildex/i18n.py has no table named {', '.join(missing)}")
        return 1
    problems = []
    for this, other in (("EN", "KO"), ("KO", "EN")):
        lacking = sorted(found[other] - found[this])
        if lacking:
            problems.append(f"error: the {this} table lacks {len(lacking)} key(s)")
            problems += [f"  {key}" for key in lacking[:20]]
    if problems:
        print("\n".join(problems))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
