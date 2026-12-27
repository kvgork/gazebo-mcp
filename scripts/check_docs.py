"""Fail on broken links, anchors and mentions of repo paths in the Markdown files.

Skips CHANGELOG.md, which names removed files on purpose. Usage: python scripts/check_docs.py
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO_URL = re.compile(r"https://github\.com/kvgork/gazebo-mcp/(?:blob|tree)/main/")
LINK = re.compile(r"\]\((?!https?:|mailto:)([^)\s]+)[^)]*\)")
TOP_DIRS = "config|demos|deployment|docs|examples|launch|models|scripts|skills|src|tests|tutorials|worlds"
MENTION = re.compile(rf"(?<![\w./-])((?:{TOP_DIRS})/[\w./-]+\.\w+)")


def markdown_files() -> list[Path]:
    command = ["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    listed = subprocess.run([*command, "--", "*.md", ":!CHANGELOG.md"], capture_output=True, check=True)
    paths = [ROOT / name for name in sorted(set(listed.stdout.decode().split("\0"))) if name]
    return [path for path in paths if path.is_file()]


def anchors(path: Path) -> set[str]:
    """The heading anchors GitHub makes, with -1, -2 for repeated headings."""
    text = re.sub(r"^(```|~~~).*?^\1", "", path.read_text(), flags=re.M | re.S)
    found: dict[str, int] = {}
    for heading in re.findall(r"^#{1,6} +(.+?)[ #]*$", text, flags=re.M):
        title = re.sub(r"\[([^]]*)\]\([^)]*\)", r"\1", heading).lower()
        slug = re.sub(r"[^\w\- ]", "", title).replace(" ", "-")
        found[slug] = found.get(slug, -1) + 1
    return {slug if n == 0 else f"{slug}-{n}" for slug, last in found.items() for n in range(last + 1)}


def problems(path: Path):
    for number, line in enumerate(path.read_text().splitlines(), 1):
        local = REPO_URL.sub("/", line)  # a link to this repo on GitHub is a link to the file
        for link in LINK.findall(local):
            name, _, anchor = link.partition("#")
            target = path if not name else ROOT / name[1:] if name[0] == "/" else path.parent / name
            if not target.exists():
                yield number, f"{link} does not exist"
            elif anchor and target.suffix == ".md" and anchor not in anchors(target):
                yield number, f"{link}: no heading makes this anchor"
        for name in MENTION.findall(line):
            if not (ROOT / name).exists():
                yield number, f"{name} does not exist"


def main() -> int:
    found = [(path, *problem) for path in markdown_files() for problem in problems(path)]
    for path, number, message in found:
        print(f"{path.relative_to(ROOT)}:{number}: {message}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
