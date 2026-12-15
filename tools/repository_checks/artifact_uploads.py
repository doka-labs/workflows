"""Check that every artifact upload in this repository's workflows names individual text evidence files.

WHY: Uploading a whole tool output directory has carried build by-products into
evidence twice in the doka-labs repositories. The NuGet HTTP cache in the audit
evidence failed uploads in MySql, SafeMigrations and NestedSet in October 2026
(cache file names contain ':'). In SafeMigrations three self-contained EF
migration bundles of 60.3 MB each, uploaded uncompressed in every database cell
of every CI run, made up 181 of 194 MB per artifact and about 53 GB of
artifact storage within 14 days (November 2026). Naming each file, limiting
uploads to text formats and keeping compression on prevents both.
"""

from __future__ import annotations

import re
from pathlib import Path

TEXT_EXTENSIONS = frozenset((".json", ".log", ".trx", ".txt", ".sql", ".md", ".xml", ".csv", ".sarif"))
GLOB_CHARACTERS = re.compile(r"[*?\[\]]")

# WHY: upload-artifact reads path and compression-level with getInput, which applies JavaScript trim().
# Python's default strip misses U+FEFF, so a quoted exclusion could otherwise look like a literal path.
# https://github.com/actions/upload-artifact/blob/cf430e030ddbb5b0abf93d22962f4752f3646cd9/src/upload/input-helper.ts#L8-L40
# https://github.com/actions/toolkit/blob/main/packages/core/src/core.ts#L141-L152
# https://tc39.es/ecma262/multipage/text-processing.html#sec-trimstring
INPUT_WHITESPACE = (" \t\n\r\v\f\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008"
                    "\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff")

# WHY: YAML permits multiple spaces and tabs between a key's colon and its value, outside indentation.
# https://yaml.org/spec/1.2.2/#62-separation-spaces
UPLOAD = re.compile(r"^(?P<indent> *)(?:- )?uses:[ \t]+[\"']?actions/upload-artifact@", re.MULTILINE)


class UploadError(RuntimeError):
    """An artifact upload would not be limited to named text evidence files."""


def _with_block(lines: list[str], start: int, indent: int, where: str) -> dict[str, list[str]]:
    """Group each input with its continuation lines, including any indented literal data."""
    inputs = {}
    inside = False
    key_indent = None
    key = ""

    for line in lines[start + 1:]:
        stripped = line.strip()
        current = len(line) - len(line.lstrip(" "))

        if not stripped:
            continue

        if key_indent is not None and current > key_indent:
            inputs[key].append(line)
            continue

        if stripped.startswith("#"):
            # WHY: This comment is outside the input. Later comments can be indented again without
            # becoming part of its literal content. https://yaml.org/spec/1.2.2/#8112-block-chomping-indicator
            key_indent = None
            continue

        if current < indent or (current == indent and stripped.startswith("- ")):
            break

        if not inside:
            inside = current == indent and re.fullmatch(r"with:(?:[ \t]+#.*)?", stripped) is not None
            continue

        if current == indent:
            break

        key, separator, value = stripped.partition(":")
        key = key.strip().lower()

        if not separator or not re.fullmatch(r"[\w-]+", key) or key in inputs:
            raise UploadError(f"{where}: unsupported or duplicate upload input '{key}'.")

        key_indent = current
        inputs[key] = [value.strip()]

    return inputs


def _scalar(lines: list[str], where: str) -> list[str]:
    """Read the repository's single-line scalars and literal lists of paths."""
    value, *continuation = lines

    # WHY: The first non-empty line fixes the literal indentation. A less indented comment ends the block,
    # and later comments may be indented again. At content indentation a leading '#' belongs to the path.
    # https://yaml.org/spec/1.2.2/#8111-block-indentation-indicator
    # https://yaml.org/spec/1.2.2/#8112-block-chomping-indicator
    if re.fullmatch(r"\|[-+]?(?:[ \t]+#.*)?", value):
        if not continuation:
            raise UploadError(f"{where} is empty.")

        prefix = " " * (len(continuation[0]) - len(continuation[0].lstrip(" ")))
        entries = []

        for index, line in enumerate(continuation):
            if not line.startswith(prefix):
                if any(not item.lstrip().startswith("#") for item in continuation[index:]):
                    raise UploadError(f"{where} has an invalid literal indentation.")

                break

            entries.append(line.strip(INPUT_WHITESPACE))

        return entries

    # WHY: Comments require separation outside quotes. Guessing where an escape or a folded line ends
    # could turn a binary input into a text file, so reject unsupported forms instead.
    # https://yaml.org/spec/1.2.2/#66-comments
    # https://yaml.org/spec/1.2.2/#73-flow-scalar-styles
    if any(not line.lstrip().startswith("#") for line in continuation):
        raise UploadError(f"{where} has an unsupported continuation.")

    quoted = re.fullmatch(r"""('(?:[^']|'')*'|"[^"\\]*")(?:[ \t]+#.*)?""", value)
    if quoted:
        content = quoted[1][1:-1].strip(INPUT_WHITESPACE)

        return [content.replace("''", "'") if value.startswith("'") else content]

    if value and value[0] not in "'\"#|>&*![{":
        return [re.split(r"[ \t]+#", value, maxsplit=1)[0].strip(INPUT_WHITESPACE)]

    raise UploadError(f"{where} has an unsupported YAML value.")


def _paths(inputs: dict[str, list[str]], where: str) -> list[str]:
    """Require explicit compression levels to be verifiable before checking the paths."""
    if "compression-level" in inputs:
        # WHY: Level zero disables compression. A dynamic input would leave that decision unchecked.
        # https://github.com/actions/upload-artifact#altering-compressions-level-speed-v-size
        levels = _scalar(inputs["compression-level"], f"{where}: compression-level")
        if len(levels) != 1 or not re.fullmatch("[0-9]", levels[0]):
            raise UploadError(f"{where}: unsupported compression-level.")

        if levels[0] == "0":
            raise UploadError(f"{where}: compression-level 0 uploads evidence uncompressed.")

    if "path" not in inputs:
        raise UploadError(f"{where}: an upload step has no path input.")

    return _scalar(inputs["path"], f"{where}: path")


def check_workflow(text: str, label: str) -> int:
    """Check every upload step of one workflow and return how many were checked."""
    lines = text.splitlines()
    count = 0

    for number, line in enumerate(lines):
        match = UPLOAD.match(line)
        if not match:
            continue

        count += 1
        indent = len(match["indent"]) + (2 if line.lstrip().startswith("- ") else 0)
        where = f"{label}:{number + 1}"
        block = _with_block(lines, number, indent, where)

        for path in _paths(block, where):
            name = path.rsplit("/", 1)[-1]
            if GLOB_CHARACTERS.search(path) or path.startswith("!"):
                raise UploadError(f"{where}: '{path}' is a pattern; name each evidence file.")

            if ".." in path.split("/") or path.endswith("/"):
                raise UploadError(f"{where}: '{path}' is not a single file inside the workspace.")

            if Path(name).suffix.lower() not in TEXT_EXTENSIONS:
                raise UploadError(f"{where}: '{path}' is not a text evidence file "
                                  f"({', '.join(sorted(TEXT_EXTENSIONS))}).")

    return count


def check_repository(root: Path) -> int:
    """Check all workflows of the repository and return the number of upload steps."""
    total = 0

    # WHY: GitHub reads workflow files with both extensions: "Workflow files use YAML syntax, and must have either a
    # .yml or .yaml file extension." https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax
    workflows = root / ".github" / "workflows"

    for path in sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml")]):
        total += check_workflow(path.read_text(encoding="utf-8"), path.relative_to(root).as_posix())

    return total
