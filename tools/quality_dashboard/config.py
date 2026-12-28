"""The quality dashboard settings of a product repository: `.github/quality-dashboard.json`.

The file holds presentation only. Thresholds, including those for patch
coverage and regression, are policy and live in `.github/coverage-policy.json`.
"""

from __future__ import annotations

import re
from pathlib import Path

from tools.coverage import coverage
from tools.quality_dashboard import reports

CONFIG_PATH = ".github/quality-dashboard.json"
FIELDS = {"schemaVersion", "enabled", "includePrereleases", "publishSourceText"}
DISABLED = {"schemaVersion": 1, "enabled": False, "includePrereleases": False, "publishSourceText": False}
OPTIONAL = {"reports", "reportLinkHosts"}

# WHY: An entry is one exact host in the form the browser reports it: lowercase
# ASCII, without scheme, port or wildcard. A numeric last label would be an
# IPv4 address. The lengths are the DNS limits.
# https://url.spec.whatwg.org/#concept-domain-to-ascii
# https://url.spec.whatwg.org/#ends-in-a-number-checker
# https://www.rfc-editor.org/rfc/rfc1035#section-2.3.4
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
HOST = re.compile(rf"(?=.{{1,253}}\Z)(?:{LABEL}\.)+(?=[a-z]){LABEL}")
MAX_LINK_HOSTS = 32


class ConfigError(RuntimeError):
    """The dashboard settings are invalid."""


def parse(data: bytes | str) -> dict:
    """Parse and validate the dashboard settings."""
    try:
        value = coverage.decode(data, "quality-dashboard.json")
    except coverage.CoverageError as error:
        raise ConfigError(str(error)) from error

    if (not isinstance(value, dict) or set(value) - OPTIONAL != FIELDS
            or not coverage.schema_version_one(value["schemaVersion"])):
        raise ConfigError(f"quality-dashboard.json must use schemaVersion 1 with exactly: "
                          f"{', '.join(sorted(FIELDS))} and optionally reports and reportLinkHosts.")

    for name in sorted(FIELDS - {"schemaVersion"}):
        if type(value[name]) is not bool:
            raise ConfigError(f"quality-dashboard.json {name} must be true or false.")

    # WHY: Display settings select verified assets only. Their absence cannot
    # create a delivery requirement for an older release (docs/workflows/releases.md).
    if "reports" in value:
        try:
            reports.validate(value["reports"], field="title")
        except reports.ReportError as error:
            raise ConfigError(str(error)) from error

    if "reportLinkHosts" in value:
        hosts = value["reportLinkHosts"]
        if (not isinstance(hosts, list) or len(hosts) > MAX_LINK_HOSTS
                or not all(isinstance(host, str) and HOST.fullmatch(host) for host in hosts)
                or len(set(hosts)) != len(hosts)):
            raise ConfigError(f"quality-dashboard.json reportLinkHosts must list at most {MAX_LINK_HOSTS} different "
                              "host names in lowercase, for example www.rfc-editor.org, without scheme, port, path "
                              "or wildcard.")

    # WHY: The source text and the pre-release filter belong to a dashboard that exists; set without it they would
    # read as published although nothing is.
    if not value["enabled"] and (value["includePrereleases"] or value["publishSourceText"] or value.get("reports")
                                 or value.get("reportLinkHosts")):
        raise ConfigError("quality-dashboard.json enables options of a dashboard that is not enabled.")

    return value


def load(root: Path) -> dict:
    """Read the settings of a checkout; a repository without the file has no dashboard."""
    path = root / CONFIG_PATH
    if not path.is_file():
        return dict(DISABLED)

    try:
        return parse(path.read_bytes())
    except OSError as error:
        raise ConfigError("Cannot read quality-dashboard.json.") from error
