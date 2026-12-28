"""Static entry points for the documentation release's interactive reports."""

from __future__ import annotations

import hashlib
import html
import json
from pathlib import Path

# WHY: A sandboxed document has an opaque origin. Some self-contained reports
# read localStorage during startup, before installing their filters. Give them
# a page-local preference map, never access to the site's persistent storage.
# https://html.spec.whatwg.org/multipage/webstorage.html#dom-localstorage
FRAME_SCRIPT = Path(__file__).with_name("report-frame.js").read_text(encoding="ascii")
LINK_SCRIPT = Path(__file__).with_name("report-links.js").read_text(encoding="ascii")


def wrapper(title: str, tag: str, commit: str, content: bytes, hosts: list[str]) -> bytes:
    """Put the document only inside an opaque-origin frame, even on direct visits."""
    # WHY: srcdoc needs attribute escaping as well as a sandbox. Serving the
    # input as a sibling resource would bypass the sandbox on a direct visit.
    # Never combine allow-scripts with allow-same-origin for producer content.
    # Never add allow-popups either: it would open any address, not only the
    # hosts of reportLinkHosts that report-links.js checks.
    # https://html.spec.whatwg.org/multipage/iframe-embed-object.html#attr-iframe-sandbox
    # https://html.spec.whatwg.org/multipage/iframe-embed-object.html#attr-iframe-srcdoc
    # WHY: srcdoc inherits the wrapper policy. Block network resources and
    # connections, forms and base changes. The inner policy also bans frames.
    # This is isolation for reviewed public content, not a secrets filter.
    # https://www.w3.org/TR/CSP3/#security-inherit-csp
    # https://www.w3.org/TR/CSP3/#meta-element
    policy = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
              "img-src data:; font-src data:; base-uri 'none'; form-action 'none'")
    document = (f'<!doctype html><meta http-equiv="Content-Security-Policy" content="{policy}">'
                + f"<script>{FRAME_SCRIPT}</script>" + content.decode("utf-8-sig"))
    label = html.escape(title)

    # WHY: config.py admits only host names, so the list cannot end the script.
    links = f"<script>\nconst hosts = {json.dumps(hosts)};\n{LINK_SCRIPT}</script>\n" if hosts else ""

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{policy}; frame-src 'self'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{label} | Quality</title>
<style>
  body {{ margin: 0; display: flex; flex-direction: column; height: 100dvh;
          font: 1rem/1.5 system-ui, sans-serif; color: #eef4fa; background: #162538; }}
  header {{ display: flex; align-items: baseline; flex-wrap: wrap; gap: .4rem 1.2rem; padding: .8rem 1.2rem; }}
  a {{ color: #a7deff; }}
  code {{ overflow-wrap: anywhere; }}
  iframe {{ flex: 1; width: 100%; border: 0; background: white; }}
</style>
</head>
<body>
<header>
  <a href="../../reports.html">Quality / Reports</a>
  <strong>{label}</strong>
  <span>Release {html.escape(tag)}</span>
  <span>Tested commit <code>{html.escape(commit)}</code></span>
</header>
<iframe title="{label}" sandbox="allow-scripts" referrerpolicy="no-referrer"
        srcdoc="{html.escape(document)}"></iframe>
{links}</body>
</html>
""".encode()


def write(directory: Path, entries: list[dict], selected: list[dict], tag: str,
          hosts: list[str]) -> list[dict]:
    """Select by both ID and asset, never by title, history order or nearest release."""
    owner = next((entry["evidence"] for entry in entries if entry["tag"] == tag), None)
    if not owner or not selected:
        return []

    manifest = owner["manifest"]
    assets = {item["id"]: item["asset"] for item in manifest.get("reports", [])}
    pages = []

    for item in selected:
        if assets.get(item["id"]) != item["asset"]:
            continue

        content = owner["reports"][item["asset"]]
        page = wrapper(item["title"], tag, manifest["commit"], content, hosts)
        path = directory / item["id"] / "index.html"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(page)

        pages.append({"id": item["id"], "title": item["title"], "sha256": hashlib.sha256(page).hexdigest()})

    return pages
