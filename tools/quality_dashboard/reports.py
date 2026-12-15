"""The shared contract for declared, qualified and displayed HTML reports."""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

from tools.coverage import coverage

# WHY: A single interactive SCIM report measured about 600 KiB. Allow room for
# larger result sets while bounding ZIP expansion, both handoffs and srcdoc.
# These are project limits, documented in docs/workflows/releases.md.
MAX_REPORTS = 8
MAX_BYTES = 4 * 1024 * 1024
BUNDLE = "reports.json"
SEGMENT = r"[a-z0-9]+(?:-[a-z0-9]+)*"


class ReportError(ValueError):
    """The report declaration or delivery violates the release contract."""


def validate(items: list, *, field: str | None = None) -> None:
    """Check the same ID and asset rules before accepting any path or URL."""
    if not isinstance(items, list) or len(items) > MAX_REPORTS or (not items and field != "title"):
        raise ReportError(f"Expected a report list with at most {MAX_REPORTS} entries.")

    fields = {"id", "asset"}
    if field:
        fields.add(field)

    seen = {key: set() for key in fields - {"sha256"}}

    for item in items:
        if not isinstance(item, dict) or set(item) != fields or not all(isinstance(v, str) for v in item.values()):
            raise ReportError(f"Each report needs exactly {', '.join(sorted(fields))} as strings.")

        # WHY: Restrict the basename too. GitHub can rename uploaded assets with special
        # characters, breaking the name bound by the attested candidate manifest.
        # https://docs.github.com/en/rest/releases/assets#upload-a-release-asset
        if len(item["id"]) > 64 or not re.fullmatch(SEGMENT, item["id"]):
            raise ReportError("Invalid report id.")

        if len(item["asset"]) > 128 or not re.fullmatch(SEGMENT + r"\.html", item["asset"]):
            raise ReportError("Invalid report asset.")

        if field == "title":
            title = item[field]
            if not title or title != title.strip() or not title.isprintable() or len(title) > 120:
                raise ReportError("Invalid report title.")

        if field == "sha256" and not re.fullmatch("[0-9a-f]{64}", item[field]):
            raise ReportError("Invalid report digest.")

        for key, values in seen.items():
            value = item[key].casefold()
            if value in values:
                raise ReportError(f"Duplicate report {key}.")

            values.add(value)


def bindings(document: dict) -> dict[str, str]:
    """Only a candidate carrying the dashboard evidence can carry reports."""
    if "reports" not in document:
        return {}

    if not document.get("evidence"):
        raise ReportError("Reports require qualified dashboard evidence.")

    validate(document["reports"], field="sha256")

    return {item["asset"]: item["sha256"] for item in document["reports"]}


def encode(data: bytes) -> str:
    # WHY: Both runner handoffs carry named JSON files. Text-mode reads would
    # translate CRLF and invalidate the digest of a producer's original HTML.
    # https://docs.python.org/3/library/base64.html#base64.b64encode
    return base64.b64encode(data).decode("ascii")


def restore(files: dict, expected: dict[str, str], output: Path) -> None:
    """Check the entire handoff before writing any report."""
    if not isinstance(files, dict) or files.keys() != expected.keys():
        raise ReportError("The report handoff differs from the attested inventory.")

    checked = {}
    for name, digest in expected.items():
        try:
            data = base64.b64decode(files[name], validate=True)
        except (ValueError, TypeError) as error:
            raise ReportError(f"Invalid report encoding for {name}.") from error

        if not 0 < len(data) <= MAX_BYTES or hashlib.sha256(data).hexdigest() != digest:
            raise ReportError(f"{name} differs from the qualified report.")

        checked[name] = data

    for name, data in checked.items():
        (output / name).write_bytes(data)


def unpack(path: Path, expected: dict[str, str], output: Path) -> None:
    """Read the fixed qualification handoff, bounded for base64 expansion."""
    limit = 2 * MAX_REPORTS * MAX_BYTES
    if not path.is_file() or path.is_symlink() or path.stat().st_size > limit:
        raise ReportError("The qualified report bundle is missing or too large.")

    try:
        files = coverage.decode(path.read_bytes(), BUNDLE, limit=limit)
    except coverage.CoverageError as error:
        raise ReportError(str(error)) from error

    restore(files, expected, output)
