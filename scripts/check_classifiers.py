"""Fail when a built wheel has a classifier that PyPI rejects.

`twine check` does not look at classifiers, so an unknown one only shows up as a
400 error during the upload. Usage: python scripts/check_classifiers.py dist/*.whl
"""

import email
import sys
import zipfile

from trove_classifiers import classifiers as known


def unknown_classifiers(wheel: str) -> list[str]:
    with zipfile.ZipFile(wheel) as archive:
        name = next(n for n in archive.namelist() if n.endswith(".dist-info/METADATA"))
        metadata = email.message_from_bytes(archive.read(name))
    return [c for c in metadata.get_all("Classifier", []) if c not in known]


def main(wheels: list[str]) -> int:
    if not wheels:
        print("usage: check_classifiers.py WHEEL...", file=sys.stderr)
        return 2
    status = 0
    for wheel in wheels:
        for classifier in unknown_classifiers(wheel):
            print(f"{wheel}: PyPI does not know the classifier {classifier!r}", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
