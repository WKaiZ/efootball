import difflib
import sys
from pathlib import Path


def without_padding(lines):
    return [" ".join(line.split()) for line in lines]


def squad_changes(previous, current):
    matcher = difflib.SequenceMatcher(a=without_padding(previous), b=without_padding(current), autojunk=False)
    return [
        (previous[i1:i2], current[j1:j2])
        for tag, i1, i2, j1, j2 in matcher.get_opcodes()
        if tag != "equal"
    ]


def main():
    previous = Path(sys.argv[1]).read_text(encoding="utf-8").splitlines()
    current = Path(sys.argv[2]).read_text(encoding="utf-8").splitlines()
    color = sys.stdout.isatty()
    changes = squad_changes(previous, current)
    if not changes:
        print("No squad changes.")
        return
    for index, (before, after) in enumerate(changes):
        if index:
            print()
        print("Before:")
        for line in before or ["(none)"]:
            print(f"\033[1;31m{line}\033[0m" if color and before else line)
        print("After:")
        for line in after or ["(none)"]:
            print(f"\033[1;32m{line}\033[0m" if color and after else line)


if __name__ == "__main__":
    main()
