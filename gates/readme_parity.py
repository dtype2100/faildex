"""faildex gate `readme-parity`: README.md and README.ko.md keep the same shape.

Both READMEs must have the same headings (the same levels, in the same order) and the
same code blocks (the same language tag and the same text, in the same order). Prose is
free to differ: it is translated. Reads the two files in the project's top folder and
changes nothing; exit 0 passes, exit 1 fails with what differs.
"""

import re
import sys
from pathlib import Path

FENCE = re.compile(r"^```([^\n]*)\n(.*?)^```$", re.MULTILINE | re.DOTALL)
HEADING = re.compile(r"^(#+) (.+)$", re.MULTILINE)


def shape(path: Path) -> tuple[list[tuple[int, str]], list[tuple[str, str]]]:
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    blocks = FENCE.findall(text)
    prose = FENCE.sub("", text)
    return [(len(m.group(1)), m.group(2)) for m in HEADING.finditer(prose)], blocks


def main() -> int:
    (en_heads, en_blocks), (ko_heads, ko_blocks) = shape(Path("README.md")), shape(
        Path("README.ko.md")
    )
    problems = []
    if [level for level, _ in en_heads] != [level for level, _ in ko_heads]:
        problems.append(
            f"error: README.md has {len(en_heads)} headings and README.ko.md {len(ko_heads)}, "
            "or their levels differ"
        )
        for n, (en, ko) in enumerate(zip(en_heads, ko_heads), start=1):
            if en[0] != ko[0]:
                problems.append(f"  heading {n}: {'#' * en[0]} {en[1]} | {'#' * ko[0]} {ko[1]}")
                break
    if len(en_blocks) != len(ko_blocks):
        problems.append(
            f"error: README.md has {len(en_blocks)} code blocks and README.ko.md {len(ko_blocks)}"
        )
    for n, (en, ko) in enumerate(zip(en_blocks, ko_blocks), start=1):
        if en != ko:
            problems.append(f"error: code block {n} differs between README.md and README.ko.md")
            problems.append(f"  README.md:    {en[1].splitlines()[:1]}")
            problems.append(f"  README.ko.md: {ko[1].splitlines()[:1]}")
            break
    if problems:
        print("\n".join(problems))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
