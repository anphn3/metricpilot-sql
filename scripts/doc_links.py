"""Line numbers in the documents: python -m scripts.doc_links [--write]

A link such as [`check_cost`](src/metricpilot/sql/cost.py#L19) names what it points at, so that this script can tell
whether line 19 is still where that is. `Class.method` picks one of several, and a label may repeat the place in
words for readers on paper: [`check_cost`, cost.py:19](…). Without --write the stale links are listed and the exit code
is 1; tests/test_docs.py does the same.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from collections.abc import Iterator
from functools import cache
from pathlib import Path

from metricpilot.settings import PROJECT_ROOT

DOCUMENTS = ("README.md", "ARCHITECTURE.md", "docs/DEMO_SCRIPT.md", "docs/INTERVIEW_DEEP_DIVE.md")
LINE_LINK = re.compile(r"\[(?P<label>[^\]\n]*)\]\((?P<path>[^)\s#]*)#L(?P<line>\d+)\)")
_LABEL = re.compile(r"`(?P<name>[\w.]+)`(?:, (?P<file>[\w.-]+):\d+)?")


@cache
def definitions(file: Path) -> dict[str, int]:
    """`name` and `Class.name` -> line. Of several functions with one name, the short form means the first."""
    found: dict[str, int] = {}

    def names(node: ast.stmt) -> list[str]:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            return [node.name]
        targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
        return [target.id for target in targets if isinstance(target, ast.Name)]

    def walk(body: list[ast.stmt], owner: str) -> None:
        for node in body:
            for name in names(node):
                found.setdefault(name, node.lineno)
                found.setdefault(owner + name, node.lineno)
            if isinstance(node, ast.ClassDef):
                walk(node.body, f"{node.name}.")

    walk(ast.parse(file.read_text(encoding="utf-8")).body, "")
    return found


def _corrected(link: re.Match[str], folder: Path) -> str:
    label = _LABEL.fullmatch(link["label"])
    if label is None:
        raise ValueError(f"{link[0]} points at a line, so its label has to be `the name of what is there`")
    file = (folder / link["path"]).resolve()
    line = definitions(file).get(label["name"]) if file.suffix == ".py" and file.is_file() else None
    if line is None:
        raise ValueError(f"{link[0]}: nothing there is called {label['name']}")
    text = f"`{label['name']}`" + (f", {file.name}:{line}" if label["file"] else "")
    return f"[{text}]({link['path']}#L{line})"


def stale_links(document: Path) -> Iterator[tuple[str, str]]:
    """What is written, and what it should be."""
    for link in LINE_LINK.finditer(document.read_text(encoding="utf-8")):
        right = _corrected(link, document.parent)
        if right != link[0]:
            yield link[0], right


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--write", action="store_true", help="correct the documents")
    write = parser.parse_args().write
    stale = 0
    for name in DOCUMENTS:
        document = PROJECT_ROOT / name
        text = document.read_text(encoding="utf-8")
        for written, right in stale_links(document):
            stale += 1
            print(f"{name}: {written} -> {right}")
            text = text.replace(written, right)
        if write:
            document.write_text(text, encoding="utf-8", newline="\n")
    print(f"{stale} stale" + (", corrected" if write and stale else ""))
    return 1 if stale and not write else 0


if __name__ == "__main__":
    sys.exit(main())
