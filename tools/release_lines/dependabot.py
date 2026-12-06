"""Generate `.github/dependabot.yml` from a template and the active release lines.

The template `.github/dependabot-template.yml` holds one entry per ecosystem
and directory (schedule, cooldown, groups, own ignore rules) without
`target-branch`. The generator writes each entry once per active line with
that line's `target-branch` and adds the line boundaries:

- `dotnet-sdk`: no major updates.
- `nuget`, coupled toolchain: framework-coupled packages stay below the next
  major of the line. Independent toolchain: framework-coupled packages get no
  major updates at all; a new framework major arrives with its target framework.

Only the bounded template shape below is read; it is not a general YAML parser.
"""

from __future__ import annotations

import re

from tools.release_lines import policy as policies

HEADER = "version: 2\nupdates:\n"
GENERATED_NOTICE = ("# Generated from .github/dependabot-template.yml and .github/release-policy.json by\n"
                    "# doka-labs/workflows; edit those files instead.\n")
ENTRY = re.compile(r"^  - package-ecosystem: ([a-z-]+)\n", re.MULTILINE)
KEY = re.compile(r"^    ([a-z-]+):", re.MULTILINE)
# WHY: A line keeps its SDK major: the toolchain check requires the SDK major of the line's framework, and an SDK
# major update would fail it (the same SDK rule in the Dependabot files of all three repositories).
SDK_RULE = ('      - dependency-name: "*"\n'
            "        update-types:\n"
            "          - version-update:semver-major\n")


class DependabotError(RuntimeError):
    """The template, the generated file or a line boundary is invalid."""


def entries(template: str) -> list[tuple[str, str]]:
    """Split a template into (ecosystem, block) and require the canonical bounded shape."""
    if not template.startswith(HEADER):
        raise DependabotError("The Dependabot template must start with 'version: 2' and 'updates:'.")

    body = template[len(HEADER):]
    matches = list(ENTRY.finditer(body))
    if not matches or matches[0].start() != 0 or len(matches) != body.count("package-ecosystem:"):
        raise DependabotError("Every template entry must start with '  - package-ecosystem: <name>'.")

    result = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        block = body[match.start():end].rstrip("\n") + "\n"
        keys = KEY.findall(block)
        if len(keys) != len(set(keys)):
            raise DependabotError(f"Template entry {match[1]} repeats a key.")

        if "target-branch" in keys or "target-branch" in block:
            raise DependabotError("The template must not set target-branch; the generator sets it per line.")

        if "directory" not in keys and "directories" not in keys:
            raise DependabotError(f"Template entry {match[1]} needs directory or directories.")

        # WHY: The generator appends its rules below a block-style "    ignore:" key; a flow-style value such as
        # "ignore: []" would end up as a second ignore key next to the generated one.
        if any(line.startswith("    ignore:") and line != "    ignore:" for line in block.splitlines()):
            raise DependabotError(f"Template entry {match[1]} must write ignore as a block list.")

        result.append((match[1], block))

    return result


def framework_rules(patterns: list[str], major: int, coupling: str) -> str:
    """Return the ignore rules that keep framework-coupled NuGet packages inside the line."""
    rules = ""
    for pattern in patterns:
        if coupling == "coupled":
            # WHY: ">=N.0.0-0" alone would admit prereleases like N.0.0--x: SemVer compares letter or hyphen
            # identifiers "lexically in ASCII sort order", and "-" (0x2D) sorts before "0" (0x30). The same pair
            # runs in NestedSet's generated dependabot.yml, whose last 40 Dependabot update runs succeeded.
            # https://semver.org/spec/v2.0.0.html
            rules += (f'      - dependency-name: "{pattern}"\n'
                      f'        versions: [">={major + 1}.0.0-0", ">={major + 1}.0.0--"]\n')
        else:
            rules += (f'      - dependency-name: "{pattern}"\n'
                      "        update-types:\n"
                      "          - version-update:semver-major\n")

    return rules


NAME = re.compile(r"""[A-Za-z0-9_.*-]+|"[A-Za-z0-9_.*-]+"|'[A-Za-z0-9_.*-]+'""")


def _ignore_extent(lines: list[str]) -> tuple[int, int] | None:
    """Return the line range of the rules below a block's `ignore:` key, or None without that key."""
    try:
        start = [line.rstrip("\n") for line in lines].index("    ignore:") + 1
    except ValueError:
        return None

    # WHY: A comment does not end a YAML block whatever its indentation, so the rules run to the last line that is
    # indented below the key before the next key of the entry. The checker and the place where the generator adds
    # its rules use this one range; with a range that ended at a comment the generator wrote its rules into the
    # middle of a template rule, and the rest of that rule fell under the last generated one.
    # https://yaml.org/spec/1.2.2/#3233-comments
    end = start
    for index in range(start, len(lines)):
        line = lines[index].rstrip("\n")
        if not line.strip() or line.strip().startswith("#"):
            continue

        if not line.startswith("      "):
            break

        end = index + 1

    return start, end


def _template_ignores(block: str) -> list[tuple[str, list[str]]]:
    """Return the dependency name and the other lines of each of the template's own ignore rules."""
    lines = block.splitlines()
    extent = _ignore_extent(lines)
    if extent is None:
        return []

    # WHY: The tools carry no YAML parser, so the rules are read in one narrow form and anything else is rejected
    # instead of guessed: the name first, as a plain or quoted token, every other key indented below it, and
    # comments on their own lines. A comment after the name was read as part of the name, and a rule read only up
    # to its first blank line let a `versions` key after that line pass.
    items: list[tuple[str, list[str]]] = []
    for line in lines[extent[0]:extent[1]]:
        if not line.strip() or line.strip().startswith("#"):
            continue

        if re.search(r"\s#", line):
            raise DependabotError(f"Write the comment of a template ignore rule on its own line: {line.strip()}")

        if line.startswith("      - "):
            name = line[8:].removeprefix("dependency-name:").strip()
            if not line[8:].startswith("dependency-name: ") or NAME.fullmatch(name) is None:
                raise DependabotError("Every template ignore rule starts with '- dependency-name: <name>', the "
                                      f"name plain or quoted: {line.strip()}")

            items.append((name.strip("\"'"), []))
        elif items and line.startswith("        ") and not line.strip().startswith("dependency-name:"):
            items[-1][1].append(line.strip())
        else:
            raise DependabotError(f"Unexpected line in the template's ignore rules: {line.strip()}")

    return items


def _only_minor_and_patch(body: list[str]) -> bool:
    """Tell whether an ignore rule restricts nothing but minor and patch updates."""
    return (len(body) > 1 and body[0] == "update-types:"
            and all(line in ("- version-update:semver-minor", "- version-update:semver-patch") for line in body[1:]))


def _overlap(left: str, right: str) -> bool:
    """Tell whether two dependency names with `*` wildcards can match the same package, ignoring case."""
    # WHY: Dependabot applies every ignore rule whose name matches a dependency, and `*` stands for any run of
    # characters, so a rule for Prefix.Package also governs a package the policy lists as Prefix.*.
    # https://docs.github.com/en/code-security/reference/supply-chain-security/dependabot-options-reference#ignore
    left, right = left.lower(), right.lower()
    seen: set[tuple[int, int]] = set()
    pending = [(0, 0)]
    while pending:
        a, b = pending.pop()
        if (a, b) in seen:
            continue

        seen.add((a, b))
        if a == len(left) and b == len(right):
            return True

        if a < len(left) and left[a] == "*":
            pending.append((a + 1, b))
            if b < len(right):
                pending.append((a, b + 1))

        if b < len(right) and right[b] == "*":
            pending.append((a, b + 1))
            if a < len(left):
                pending.append((a + 1, b))

        if a < len(left) and b < len(right) and left[a] == right[b] and left[a] != "*":
            pending.append((a + 1, b + 1))

    return False


def with_rules(block: str, rules: str) -> str:
    """Add ignore rules to a block, after the template's own ignore rules when it has any."""
    lines = block.splitlines(keepends=True)
    extent = _ignore_extent(lines)
    if extent is None:
        return block + "    ignore:\n" + rules

    end = extent[1]
    while end < len(lines) and not lines[end].strip():
        end += 1

    return "".join(lines[:end]) + rules + "".join(lines[end:])


def render(policy: dict, template: str) -> str:
    """Render the Dependabot configuration for all active lines."""
    validated = policies.validate_policy(policy)
    settings = validated["toolchain"]
    patterns = settings["frameworkPackages"] + settings["majorCeilingPackages"]
    blocks = entries(template)
    for ecosystem, block in blocks:
        if ecosystem in ("dotnet-sdk", "nuget"):
            rules = _template_ignores(block)
            if ecosystem == "dotnet-sdk" and rules:
                raise DependabotError("The dotnet-sdk template entry must not set ignore rules; the generator does.")

            # WHY: A repository may keep a framework package on a reviewed patch range and admit its patches
            # through its own tests (MySql's EF Core range), so the template may ignore minor and patch updates.
            # Major updates and version ranges stay with the generator, which derives them from the line.
            clashing = [name for name, body in rules
                        if any(_overlap(name, pattern) for pattern in patterns)
                        and not _only_minor_and_patch(body)]
            if clashing:
                raise DependabotError("A template ignore rule that can match a framework package may only list "
                                      "the update types semver-minor and semver-patch as a block list; the major "
                                      f"ceiling belongs to the generator: {', '.join(clashing)}.")

    lines = policies.lines_for(validated, "maintenance")
    if not lines:
        return GENERATED_NOTICE + "version: 2\nupdates: []\n"

    output = GENERATED_NOTICE + HEADER
    for line in lines:
        branch = line["sourceRef"].removeprefix("refs/heads/")
        for ecosystem, block in blocks:
            header, rest = block.split("\n", 1)
            entry = f"{header}\n    target-branch: {branch}\n{rest}"
            if ecosystem == "dotnet-sdk":
                entry = with_rules(entry, SDK_RULE)
            elif ecosystem == "nuget":
                entry = with_rules(entry, framework_rules(patterns, line["packageMajor"], settings["coupling"]))

            output += entry

    return output


def check(policy: dict, template: str, committed: str) -> None:
    """Require the committed configuration to equal the rendered one, byte for byte."""
    expected = render(policy, template)
    if committed != expected:
        raise DependabotError("dependabot.yml differs from the configuration rendered from the template and the "
                              "active release lines.")
