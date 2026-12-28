"""Classify a change as docs, reduced or full, and judge an aggregate gate by that scope.

A product repository declares documentation and optionally an isolated Python area.
Build inputs always take precedence. Only pull requests can skip product checks.
"""

from __future__ import annotations

import fnmatch
import json
import posixpath
import re
import shlex
import subprocess
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree

from tools.coverage import coverage
from tools.quality_dashboard import config as dashboard

POLICY_PATH = Path(".github/change-scope.json")
POLICY_FIELDS = {"schemaVersion", "documentation"}
REDUCED_PATTERN = re.compile(r"(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*/)+(?:\*|[a-zA-Z0-9_][a-zA-Z0-9_.-]*)\.py")
REGULAR_MODES = {b"100644", b"100755"}
SHA = re.compile(r"[0-9a-f]{40}\Z")
# WHY: These paths decide what is built, tested, packed or run, so a change to them is never documentation only,
# whatever the policy lists; .github/** also holds the policy itself, so a pull request cannot reclassify itself.
NEVER_DOCUMENTATION = (".github/**", "global.json", "**/*.cs", "**/*.csproj", "**/*.fsproj", "**/*.vbproj",
                       "**/*.sqlproj", "**/*.props", "**/*.targets", "**/*.proj", "**/*.projitems", "**/*.shproj",
                       "**/*.slnx", "**/*.sln", "**/*.json", "**/*.py", "**/*.sh", "**/*.yml", "**/*.yaml",
                       "**/.editorconfig", "**/*.globalconfig", "**/*.ruleset", "**/*.snk", "**/*.rsp", "**/*.resx",
                       "**/nuget.config", "**/NuGet.Config")
IMAGE_SUFFIXES = (".png", ".svg", ".jpg", ".jpeg", ".gif", ".ico", ".webp")
PROJECT_SUFFIXES = (".csproj", ".fsproj", ".vbproj", ".sqlproj")
IMPORT_SUFFIXES = (".props", ".targets", ".proj", ".projitems", ".shproj")
MSBUILD_SUFFIXES = PROJECT_SUFFIXES + IMPORT_SUFFIXES
EXCLUDED_DIRECTORIES = {"bin", "obj", "artifacts", ".git"}
# Items that name packages, projects or namespaces rather than files.
REFERENCE_ITEMS = {"PackageReference", "PackageVersion", "GlobalPackageReference", "PackageDownload",
                   "ProjectReference", "FrameworkReference", "Using", "InternalsVisibleTo", "AssemblyAttribute",
                   "Folder"}
PROPERTY = re.compile(r"[$@%]\([^)]*\)")
SIMPLE_PROPERTY = re.compile(r"\$\(([\w.-]+)\)")
# @(Item->'expression') with an optional separator; the expression names the files the item list stands for.
TRANSFORM = re.compile(r"@\([^()'>]+->\s*'([^']*)'(?:\s*,\s*'[^']*')?\s*\)")
# A quoted first argument can contain commas. An unquoted one can contain $(Property) before the path.
FILE_ARGUMENT = re.compile(r"(?:\[System\.IO\.File\]::\w+|\bExists)\s*\(\s*"
                           r"""(?:(["'`])(.+?)\1|((?:\$\([^)]+\)|[^,()])+))""", re.IGNORECASE)

# Marks a project-relative value that continues $(MSBuildProjectDirectory) without a separator.
GLUED = "\0"
# WHY: A bound against reading large data files; text that opens a file by name is far smaller.
MAX_SCANNED_BYTES = 5 * 1024 * 1024
MAX_TASK_VALUES = 64
SCOPES = ("docs", "reduced", "full")
JSON_PATTERN = "**/*.json"
INDEX_NAME = "index.json"
INDEX_FIELDS = {"schema_version", "decisions"}
INDEX_TEXT_FIELDS = ("id", "title", "status", "date", "path")
INDEX_LIST_FIELDS = ("supersedes", "amends", "amended_by", "depends_on")
INDEX_ENTRY_FIELDS = {*INDEX_TEXT_FIELDS, *INDEX_LIST_FIELDS, "superseded_by"}


class ScopeError(RuntimeError):
    """The policy, the repository or the gate results cannot prove a scope."""


def _unescape(value: str) -> str:
    """Decode each MSBuild %xx escape once, including a literal percent in %25."""
    # WHY: MSBuild converts each hex pair to one character. URL decoding would group adjacent
    # bytes as UTF-8. A second pass would turn a literal %3B from %253B into a separator.
    # https://github.com/dotnet/msbuild/blob/a7b6af355f101427db71fe56264a6663444654b2/src/Framework/EscapingUtilities.cs#L165-L203
    # https://github.com/dotnet/msbuild/blob/a7b6af355f101427db71fe56264a6663444654b2/src/Framework.UnitTests/EscapingUtilities_Tests.cs#L24
    return re.sub(r"%([0-9a-fA-F]{2})", lambda match: chr(int(match[1], 16)), value)


def load_policy(root: Path) -> tuple[list[str], list[str]]:
    """Return documentation and reduced patterns. Without a declaration both lists are empty."""
    path = root / POLICY_PATH

    # WHY: The .github exclusion protects the policy itself only if an edit to some other path cannot
    # change it through a link. https://docs.python.org/3/library/pathlib.html#pathlib.Path.is_symlink
    if path.is_symlink() or path.parent.is_symlink():
        raise ScopeError(f"{POLICY_PATH} cannot be a symbolic link or below one.")

    if not path.is_file():
        return [], []

    # WHY: Duplicate keys could silently replace a reviewed path list. Use the same strict JSON reader
    # as the dashboard and coverage policies.
    # https://docs.python.org/3/library/json.html#repeated-names-within-an-object
    try:
        policy = coverage.decode(path.read_bytes(), str(POLICY_PATH))
    except (OSError, coverage.CoverageError) as error:
        raise ScopeError(f"Cannot read {POLICY_PATH}: {error}") from error

    if (not isinstance(policy, dict) or set(policy) - {"reduced"} != POLICY_FIELDS
            or not coverage.schema_version_one(policy["schemaVersion"])):
        raise ScopeError(f"{POLICY_PATH} must use schemaVersion 1 with documentation and optionally reduced.")

    patterns = policy["documentation"]
    if (not isinstance(patterns, list) or not patterns
            or any(not isinstance(item, str) or not item or item.startswith("/") or ".." in item.split("/")
                   for item in patterns) or len(set(patterns)) != len(patterns)):
        raise ScopeError(f"{POLICY_PATH} documentation must be distinct relative path patterns.")

    # WHY: Only one literal directory at a time may opt in. A wildcard at the root or a recursive glob
    # would silently cover scripts of future projects. See docs/workflows/pull-requests.md.
    if "reduced" not in policy:
        return patterns, []

    reduced = policy["reduced"]
    if (not isinstance(reduced, list) or not reduced
            or any(not isinstance(item, str) or not REDUCED_PATTERN.fullmatch(item) for item in reduced)
            or len(set(reduced)) != len(reduced)):
        raise ScopeError(f"{POLICY_PATH} reduced needs distinct Python names or *.py below literal directories.")

    return patterns, reduced


def tracked_files(root: Path) -> list[str]:
    """Return the files Git tracks below root; every file when root is not a Git checkout."""
    completed = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, timeout=120,
                               check=False)
    if completed.returncode == 0:
        return sorted(name.decode("utf-8") for name in completed.stdout.split(b"\0") if name)

    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file())


def build_inputs(root: Path, files: list[str] | None = None, patterns: list[str] | None = None,
                 *, changes: list[str] | None = None, image_content: bool = False) -> dict:
    """Return what MSBuild can read: project directories, referenced paths, globs, file-name patterns and links."""
    files = tracked_files(root) if files is None else files
    inputs = {"directories": set(), "paths": set(), "globs": [], "names": set(), "projectRelative": set(),
              "candidates": set(), "nameTemplates": set(), "links": _links(root, files),
              "linkPaths": {name for name in files if (root / name).is_symlink()}}
    documents, definitions, roots = [], {}, set()
    for name in files:
        project = root / name
        relative = PurePosixPath(name)
        if project.suffix not in MSBUILD_SUFFIXES or project.is_symlink() or not project.is_file():
            continue

        if any(part in EXCLUDED_DIRECTORIES for part in relative.parts[:-1]):
            continue

        # WHY: SDK-style projects include the files of their directory by default (Compile, EmbeddedResource,
        # None), so nothing below a project file is documentation only.
        # https://learn.microsoft.com/dotnet/core/project-sdk/overview#default-includes-and-excludes
        if project.suffix in PROJECT_SUFFIXES:
            inputs["directories"].add(relative.parent.as_posix())

        try:
            document = ElementTree.parse(project).getroot()
        except ElementTree.ParseError as error:
            raise ScopeError(f"{relative} is not valid MSBuild XML.") from error

        documents.append((project, document))
        for group in document.iter():
            if group.tag.split("}")[-1] == "PropertyGroup":
                for prop in group:
                    name = prop.tag.split("}")[-1].lower()
                    definitions.setdefault(name, set()).add((prop.text or "").strip())

    for project, document in documents:
        roots.update(_root_definitions(root, project, document))

    consumed = _root_uses(inputs, documents, roots)
    skip_icons = image_content and not _uses_none_items(documents)

    for project, document in documents:
        parents = {child: parent for parent in document.iter() for child in parent}
        for element in document.iter():
            parent = parents.get(element)
            is_item = parent is not None and parent.tag.split("}")[-1] == "ItemGroup"
            if skip_icons and is_item and _packed_image(element):
                continue

            if is_item and element.tag.split("}")[-1] not in REFERENCE_ITEMS:
                for attribute in ("Include", "Update"):
                    for value in (element.attrib.get(attribute) or "").split(";"):
                        _add_input(inputs, root, project.parent, _unescape(value.strip()))

            # WHY: Properties and task parameters name files too (CodeAnalysisRuleSet, ReadLinesFromFile File=...);
            # a literal can name a repository file or directory that the change itself removes.
            # https://learn.microsoft.com/visualstudio/msbuild/copy-task
            values = list(element.attrib.items())
            root_definition = parent is not None and _is_root_definition(parent, element, root, project, consumed)
            if len(element) == 0 and element.text and not root_definition:
                values.append(("", element.text))

            # WHY: Tasks are children of Target. Treating every property as a task parameter
            # turns PackageReleaseNotes URLs ending in v$(Version) and item exclusions into inputs.
            # https://learn.microsoft.com/visualstudio/msbuild/target-element-msbuild#child-elements
            task = parent is not None and parent.tag.split("}")[-1] == "Target"
            if task:
                for attribute, text in element.attrib.items():
                    if attribute != "Condition" and "$(" in text:
                        values.extend((attribute, value) for value in _task_values(inputs, text, definitions))

            for attribute, text in values:
                command = element.tag.split("}")[-1] == "Exec" and attribute == "Command"
                _embedded_inputs(inputs, root, project.parent, text, command=command)

                # WHY: A literal semicolon separates items. An escaped one belongs to the path.
                # https://learn.microsoft.com/visualstudio/msbuild/how-to-escape-special-characters-in-msbuild
                for value in text.split(";"):
                    value = _unescape(value.strip())
                    _add_candidate(inputs, root, project.parent, value)

                    # WHY: A task can read ../../eng/report/$(Script).py directly or via a property.
                    # Feed path expressions through the same file-name expansion as item includes.
                    # Commands and function arguments have their own boundaries in _embedded_inputs.
                    # https://learn.microsoft.com/visualstudio/msbuild/readlinesfromfile-task
                    # https://learn.microsoft.com/visualstudio/msbuild/msbuild-properties
                    suffix = PurePosixPath(value).suffix.lower()
                    computed = (task and attribute != "Condition" and not command and "$(" in value
                                and ("/" in value or "\\" in value or bool(suffix)))
                    if computed or (image_content and suffix in IMAGE_SUFFIXES):
                        _add_input(inputs, root, project.parent, value)

    _resolve_project_relative(inputs, root, changes or [])
    _expand_name_templates(inputs, root, _property_sources(files, patterns or []), definitions,
                           _computed_metadata(documents))
    _follow_links(inputs)
    inputs["globs"] = list(dict.fromkeys(inputs["globs"]))

    # One expression for every glob and file-name pattern: matching them one by one recompiles each pattern for
    # every path (MySql yields thousands of globs from project-relative includes).
    inputs["globMatch"] = _union([glob_regex(pattern) for pattern in inputs["globs"]])
    inputs["nameMatch"] = _union([fnmatch.translate(name) for name in sorted(inputs["names"])])

    return inputs


def _task_values(inputs: dict, text: str, definitions: dict[str, set[str]]) -> set[str]:
    """Follow simple property references in task parameters, preserving escaped text."""
    # WHY: A property can supply part of a path, another property or the quotes around an Exec
    # argument. MSBuild expands properties before unescaping. Keep all declared alternatives because
    # the classifier cannot evaluate the conditions that selected them.
    # https://github.com/dotnet/msbuild/blob/a7b6af355f101427db71fe56264a6663444654b2/src/Build/Evaluation/Expander.cs#L234-L239
    # https://learn.microsoft.com/visualstudio/msbuild/msbuild-properties
    pending = [text]
    seen = {text}
    remaining = MAX_SCANNED_BYTES
    while pending:
        value = pending.pop()
        for match in SIMPLE_PROPERTY.finditer(value):
            choices = definitions.get(match[1].lower())
            if not choices:
                continue

            for choice in choices:
                # WHY: Recursive definitions and combinations of conditional values can grow
                # without bound. Keep the existing scan budget and require all checks on overflow.
                size = len(value) + value.count(match[0]) * (len(choice) - len(match[0]))
                if len(seen) >= MAX_TASK_VALUES or size > remaining:
                    inputs["names"].add("*")
                    return set()

                expanded = value.replace(match[0], choice)
                if expanded not in seen:
                    remaining -= size
                    pending.append(expanded)
                    seen.add(expanded)

            break

    return seen - {text}


def _embedded_inputs(inputs: dict, root: Path, directory: Path, text: str, *, command: bool) -> None:
    """Resolve paths within commands, function calls and transforms before splitting MSBuild item lists."""
    # WHY: Exec receives the unescaped command before the shell sees it. Decode %22 and %2F before
    # tokenization and path detection. Keep quoted arguments together, including spaces, and
    # separate redirections and pipes. An unmatched quote leaves the input unknown, so require a full run.
    # https://github.com/dotnet/msbuild/blob/a7b6af355f101427db71fe56264a6663444654b2/src/Build/Evaluation/Expander.cs#L234-L239
    # https://learn.microsoft.com/visualstudio/msbuild/exec-task
    # https://docs.python.org/3/library/shlex.html#improved-compatibility-with-shells
    paths = []
    if command:
        # WHY: Exec can also run under cmd.exe. POSIX tokenization consumes an unquoted
        # backslash, so check the Windows path spelling before losing its separators.
        # https://learn.microsoft.com/visualstudio/msbuild/exec-task#remarks
        decoded = _unescape(text)
        for line in {decoded, decoded.replace("\\", "/")}:
            lexer = shlex.shlex(line, posix=True, punctuation_chars=";<>|&")
            lexer.whitespace_split = True
            lexer.commenters = ""
            try:
                paths.extend(re.sub(r"^[-\w.]+=", "", word) for word in lexer)
            except ValueError:
                inputs["names"].add("*")
                return

    # WHY: File.ReadAllText and Exists consume the first argument. Treating every quoted argument as a path
    # would protect the entire repository when GetPathOfFileAbove starts its search at the root.
    # https://learn.microsoft.com/visualstudio/msbuild/property-functions#static-property-functions
    # https://learn.microsoft.com/visualstudio/msbuild/property-functions#msbuild-getpathoffileabove
    # https://learn.microsoft.com/visualstudio/msbuild/msbuild-conditions
    paths.extend(_unescape((match[2] or match[3]).strip()) for match in FILE_ARGUMENT.finditer(text))

    # WHY: Copy accepts transformed item lists directly. Preserve the directory and literal suffix instead
    # of matching every document of that extension. A bare output name such as Graph's
    # $(OutDir)%(Filename)%(Extension) supplies no literal directory to resolve.
    # https://learn.microsoft.com/visualstudio/msbuild/copy-task
    # https://learn.microsoft.com/visualstudio/msbuild/msbuild-transforms
    for match in TRANSFORM.finditer(text):
        paths.append(_unescape(re.sub(r"%\([^)]+\)", "*", match[1])))

    for path in paths:
        if "/" in path or "\\" in path:
            _add_candidate(inputs, root, directory, path)
            _add_input(inputs, root, directory, path)


def _packed_image(item: ElementTree.Element) -> bool:
    """Recognize a single image included only for packaging, as in the products' src/Directory.Build.props."""
    # WHY: Pack also applies to EmbeddedResource and other build actions. Only omit the plain None declaration
    # for a content change. A second reference (a task, a glob or another item) must still protect the file.
    # https://learn.microsoft.com/nuget/reference/msbuild-targets#packing-an-icon-image-file
    include = item.get("Include", "")
    return (item.tag.split("}")[-1] == "None" and item.get("Pack", "").lower() == "true"
            and len(item) == 0 and set(item.attrib) <= {"Include", "Pack", "PackagePath", "Visible"}
            and ";" not in include and PurePosixPath(include).suffix.lower() in IMAGE_SUFFIXES)


def _uses_none_items(documents: list) -> bool:
    """Keep the original inputs when a task can consume the None list without spelling out its paths."""
    # WHY: An item reference such as @(None) includes the package icon as well.
    # https://learn.microsoft.com/visualstudio/msbuild/msbuild-items#reference-items-in-a-project-file
    reference = re.compile(r"[@%]\(\s*None\b", re.IGNORECASE)
    return any(reference.search(text) for _, document in documents for element in document.iter()
               for text in (*element.attrib.values(), element.text or ""))


def _root_value(root: Path, project: Path, text: str | None) -> bool:
    """Return whether a property value is the repository root, relative to the file that sets it."""
    value = _unescape((text or "").strip()).replace("\\", "/")
    value = value.removeprefix("$(MSBuildThisFileDirectory)").removeprefix("$(MSBuildProjectDirectory)").lstrip("/")
    return (bool(value) and not PROPERTY.search(value) and set(value) <= {".", "/"}
            and _within(project.parent.resolve().relative_to(root.resolve()).as_posix(), value) == ".")


def _root_definitions(root: Path, project: Path, document: ElementTree.Element) -> set[str]:
    """Return the properties of one file that hold the repository root."""
    return {prop.tag.split("}")[-1].lower() for group in document.iter()
            if group.tag.split("}")[-1] == "PropertyGroup" for prop in group if _root_value(root, project, prop.text)}


def _is_root_definition(parent: ElementTree.Element, element: ElementTree.Element, root: Path, project: Path,
                        consumed: set[str]) -> bool:
    """Return whether an element only gives the repository root a name whose every use is known."""
    return (parent.tag.split("}")[-1] == "PropertyGroup" and element.tag.split("}")[-1].lower() in consumed
            and _root_value(root, project, element.text))


def _root_uses(inputs: dict, documents: list, roots: set[str]) -> set[str]:
    """Record the paths built from properties that hold the repository root; return the fully resolved properties."""
    # WHY: "<RepositoryRoot>$(MSBuildThisFileDirectory)../..</RepositoryRoot>" reads nothing by itself; the build
    # reads what "$(RepositoryRoot)/samples/**/*.cs" names. Taking the root itself as an input directory made
    # every file of the repository a build input. A property that is also used on its own (a working directory, an
    # argument of a function or task), that no file uses, or whose path stays unknown keeps the whole repository.
    # https://learn.microsoft.com/visualstudio/msbuild/msbuild-properties
    resolved, unresolved = set(), set()
    for name in roots:
        use = re.compile(rf"\$\(\s*{re.escape(name)}\s*(\)|\.)", re.IGNORECASE)
        default = re.compile(rf"""\s*(['"])\$\({re.escape(name)}\)\1\s*==\s*(['"])\2\s*""", re.IGNORECASE)

        for _, document in documents:
            for element in document.iter():
                texts = [(key == "Condition", text) for key, text in element.attrib.items()]
                texts.append((False, element.text or ""))
                for condition, text in texts:
                    # WHY: The guard on a default value only compares the property with an empty string.
                    # Other conditions can read paths through Exists, including paths we cannot resolve.
                    # https://learn.microsoft.com/visualstudio/msbuild/msbuild-conditions
                    if condition and default.fullmatch(text):
                        continue

                    for value in text.split(";"):
                        for match in use.finditer(value):
                            path = _path_after(value.strip(), use) if match[1] == ")" else None
                            if path is None:
                                path = _embedded_path(value, match) if match[1] == ")" else ""

                            if not _add_root_path(inputs, path):
                                unresolved.add(name)
                            else:
                                resolved.add(name)

    return resolved - unresolved


def _path_after(value: str, use: re.Pattern) -> str | None:
    """Return the rest of a value that starts with the property and names nothing else; None otherwise."""
    match = use.match(value)
    # WHY: Such a value is one path and may contain spaces; inside a longer text a space ends an unquoted path.
    return value[match.end():] if match and len(use.findall(value)) == 1 and not set(value) & set("\"'<>|") else None


def _embedded_path(value: str, match: re.Match) -> str:
    """Return the path that continues the property inside a longer text such as a command."""
    quote = value[match.start() - 1] if match.start() and value[match.start() - 1] in "\"'" else None
    end = re.compile(re.escape(quote) if quote else r"[\s\"'<>|,)]").search(value, match.end())
    return value[match.end():end.start() if end else len(value)]


def _add_root_path(inputs: dict, text: str) -> bool:
    """Record a path below the repository root; False when it is empty, the root itself or not known."""
    path = _unescape(text.strip()).replace("\\", "/").lstrip("/")
    if not path or PROPERTY.search(path) or "$(" in path:
        return False

    path = _within(".", path)
    if path in (None, "."):
        return False

    if any(character in path for character in "*?"):
        inputs["globs"].append(path)
    else:
        inputs["candidates"].add((".", path))
        # WHY: A command line can set the property to another directory, so the file name counts everywhere.
        inputs["names"].add(PurePosixPath(path).name)

    return True


def _derived_name(value: str) -> str | None:
    """Return the file-name pattern of one item transform; None for any other value."""
    match = TRANSFORM.fullmatch(value)
    if match is None:
        return None

    # WHY: "%(PackageFolder)/%(AssemblyName).dll" can name any .dll file but no document, so the literal end of the
    # name stays; brackets are escaped because the name is matched as an fnmatch pattern.
    # https://learn.microsoft.com/visualstudio/msbuild/msbuild-transforms
    name = PurePosixPath(match[1].replace("\\", "/")).name
    tail = re.split(r"\)", name)[-1] if PROPERTY.search(name) else name
    return "*" + re.sub(r"([\[*?])", r"[\1]", tail)


def _only_reformats(value: str, prop: str) -> bool:
    """Recognize the comma-separated reference paths returned by SafeMigrations' validation target."""
    # WHY: Only the list separator changes here. Other punctuation is significant: replacing '-' with '.'
    # can turn guide-md into a different input, guide.md (DerivedItemTests).
    # https://learn.microsoft.com/visualstudio/msbuild/property-functions#string-property-functions
    name = re.escape(prop)
    inner = rf"\$\({name}(?:\.Replace\(',',\s*';'\))?\)"
    return re.fullmatch(rf"(?:\$\(\[MSBuild\]::(?:Unescape|Escape)\({inner}\)\)|{inner})", value,
                        re.IGNORECASE) is not None


def _lists_items(value: str, computed: set[str]) -> bool:
    """Return whether a value lists items or one metadata of them, whose sources are recorded themselves."""
    match = TRANSFORM.fullmatch(value)
    metadata = re.fullmatch(r"%\(([\w-]+)\)", match[1]) if match is not None else None

    # WHY: Metadata computed from a property ("<Path>$(DocDir)/x.md</Path>") can name an additional input.
    # https://learn.microsoft.com/visualstudio/msbuild/msbuild-transforms
    return (re.fullmatch(r"@\([\w.-]+\)", value) is not None
            or (metadata is not None and metadata[1].lower() not in computed))


def _computed_metadata(documents: list) -> set[str]:
    """Return the item metadata, set as elements or attributes, whose value MSBuild would have to compute."""
    # WHY: MSBuild supplies Filename even without a declaration. It strips the extension, so guide.md.txt
    # can become a separate guide.md input. Tracking only the original item would miss that document.
    # https://learn.microsoft.com/visualstudio/msbuild/msbuild-well-known-item-metadata
    names = {"filename"}
    for _, document in documents:
        for group in document.iter():
            if group.tag.split("}")[-1] not in ("ItemGroup", "ItemDefinitionGroup"):
                continue

            for item in group:
                texts = [*item.attrib.items(), *((child.tag.split("}")[-1], child.text or "") for child in item)]
                names.update(name.lower() for name, text in texts if PROPERTY.search(text))

    return names


def glob_regex(pattern: str) -> str:
    """Translate a path glob into a regular expression with the meaning of PurePath.full_match."""
    parts = []
    segments = pattern.split("/")
    for index, segment in enumerate(segments):
        last = index == len(segments) - 1
        if segment == "**":
            parts.append(".*" if last else "(?:[^/]*/)*")
            continue

        piece = "".join("[^/]*" if character == "*" else "[^/]" if character == "?" else re.escape(character)
                        for character in segment)
        parts.append(piece if last else f"{piece}/")

    return "".join(parts)


def _union(expressions: list[str]) -> re.Pattern | None:
    """Compile alternatives into one full-match pattern; None when there are none."""
    return re.compile("|".join(f"(?:{expression})" for expression in expressions)) if expressions else None


def _expand_name_templates(inputs: dict, root: Path, files: list[str], definitions: dict[str, set[str]],
                           computed: set[str]) -> None:
    """Turn file names built from properties into the names the repository can give them."""
    texts = None
    for path in sorted(inputs.pop("nameTemplates")):
        if "*" in inputs["names"]:
            return

        template = PurePosixPath(path).name

        # An item list (@(Compile)) or metadata (%(Filename)) in a file name names files MSBuild derives from other
        # items, which are recorded themselves; anything else MSBuild could only compute stays unknown.
        if re.fullmatch(r"@\([^)]*\)", template):
            continue

        if "@(" in template or "%(" in template:
            inputs["names"].add("*")
            continue

        # A property can stand for a directory prefix ("$(RepositoryRoot)NOTICE.md"), so the literal rest after the
        # last property is a file name of its own unless it is only an extension.
        tail = template.rsplit(")", 1)[-1]
        if tail and not tail.startswith("."):
            inputs["names"].add(tail)

        names = {template}
        for prop in re.findall(r"\$\(([^)]*)\)", template):
            # WHY: A property a script or workflow sets ("-p:DocName=x.md", "DocName: x.md") can name any file, even
            # when a project file defines a default: "These global property values override property values that
            # are set in the project file."
            # https://learn.microsoft.com/visualstudio/msbuild/msbuild-properties#global-properties
            if texts is None:
                texts = _texts(root, files)

            setter = re.compile(rf"(?<![a-z0-9_]){re.escape(prop.lower())}\s*[=:]")
            if any(setter.search(text) for text in texts.values()):
                inputs["names"].add("*")
                names = set()
                break

            values = definitions.get(prop.lower())
            if values is None:
                # WHY: A property neither the repository's MSBuild files nor its scripts set comes from the .NET SDK
                # or MSBuild itself (ProjectDepsFilePath names a generated .deps.json) and names no tracked file.
                names = set()
                break

            # WHY: Only a standalone list reuses the recorded paths. A target can prepend another directory
            # to the same file names, so ../docs/$(Names) can read a document outside the project.
            # https://learn.microsoft.com/visualstudio/msbuild/msbuild-items#reference-items-in-a-project-file
            if path == f"$({prop})" and any(_lists_items(value, computed) for value in values):
                values = {value for value in values
                          if not _lists_items(value, computed) and not _only_reformats(value, prop)}

            if any(PROPERTY.search(value) for value in values):
                inputs["names"].add("*")
                names = set()
                break

            names = {name.replace(f"$({prop})", _unescape(value)) for name in names for value in values}

        inputs["names"].update(name for name in names if name)


def _property_sources(files: list[str], patterns: list[str]) -> list[str]:
    """Return the tracked files that can set an MSBuild property for a build."""
    # WHY: A global property is set by a command line or an environment, which scripts, workflows and other
    # configuration write. A document only describes: "RepositoryDocs: the folder of the guides" in Markdown or
    # in a declared document sets nothing, so prose must not make every file a possible build input. A protected
    # file below a declared path (docs/build.sh) still counts.
    # https://learn.microsoft.com/visualstudio/msbuild/msbuild-properties#global-properties
    sources = []
    for name in files:
        pure = PurePosixPath(name)
        if name.lower().endswith(".md"):
            continue

        if (any(pure.full_match(pattern) for pattern in patterns)
                and not any(pure.full_match(pattern) for pattern in NEVER_DOCUMENTATION)):
            continue

        sources.append(name)

    return sources


def _texts(root: Path, files: list[str]) -> dict[str, str]:
    """Return the lowered text of every tracked text file outside MSBuild files."""
    texts = {}
    for name in files:
        path = root / name
        if path.suffix in MSBUILD_SUFFIXES or path.is_symlink():
            continue

        try:
            data = path.read_bytes()
        except OSError:
            continue

        if len(data) <= MAX_SCANNED_BYTES and b"\0" not in data[:8000]:
            texts[name] = data.decode("utf-8", "ignore").lower()

    return texts


def _links(root: Path, files: list[str]) -> dict[str, str]:
    """Return every tracked symbolic link that points inside the repository, as link path to target path."""
    links, resolved_root = {}, root.resolve()
    for name in files:
        path = root / name
        if not path.is_symlink():
            continue

        try:
            links[name] = path.resolve().relative_to(resolved_root).as_posix()
        except ValueError:
            continue

    return links


def _resolve_project_relative(inputs: dict, root: Path, changes: list[str]) -> None:
    """Resolve project-relative paths and property candidates against every project directory."""
    # WHY: $(MSBuildProjectDirectory) is the directory of the project being built, and a file imported by several
    # projects resolves once per project; a relative path can leave that directory ("../../docs/rules.md"), so it
    # is resolved against every project directory, which covers each real resolution.
    # https://learn.microsoft.com/visualstudio/msbuild/msbuild-reserved-and-well-known-properties
    for relative in sorted(inputs.pop("projectRelative")):
        for directory in sorted(inputs["directories"]):
            if relative.startswith(GLUED):
                # The project directory has no final separator; the root project's absolute path would continue
                # outside the repository.
                pattern = None if directory == "." else _within(".", directory + relative[len(GLUED):])
            else:
                pattern = _within(directory, relative)

            if pattern is None:
                continue

            if any(character in pattern for character in "*?"):
                inputs["globs"].append(pattern)
            else:
                inputs["paths"].add(pattern)

    # WHY: The checkout lacks deleted paths, including the old side of a rename under --no-renames.
    # Match the diff's exact paths and their parents too, even when the last file in a directory vanished.
    # A surviving link may still name the missing input under a different spelling.
    # https://git-scm.com/docs/git-diff#_raw_output_format
    changed = set(changes)

    for link, target in inputs["links"].items():
        for name in changes:
            alias = _rebase(name, target, link)
            if alias is not None:
                changed.add(alias)

    parents = {parent.as_posix() for name in changed for parent in PurePosixPath(name).parents}

    for base, value in sorted(inputs.pop("candidates")):
        for directory in sorted({base, *inputs["directories"]}):
            path = _within(directory, value)
            if path is None:
                continue

            # WHY: A file can become a directory in the same diff. Protect both the file and its descendants.
            if path in changed:
                inputs["paths"].add(path)

            if path not in parents and not (root / path).exists():
                continue

            if path in parents or (root / path).is_dir():
                # WHY: A task that receives a directory can read anything below it, the root and directories that
                # hold projects included; Exec, for example, runs any command with it.
                # https://learn.microsoft.com/visualstudio/msbuild/exec-task
                inputs["globs"].append("**" if path == "." else f"{path}/**")
            else:
                inputs["paths"].add(path)


def _rebase(name: str, source: str, destination: str) -> str | None:
    """Translate a repository path or glob between the two spellings of a link."""
    # WHY: Git paths have no "./" prefix, but a link to the checkout root resolves to ".". Translate by
    # components in both directions. Pure paths drop the dot without consulting a deleted file on disk.
    # https://docs.python.org/3/library/pathlib.html#pure-paths
    path = PurePosixPath(name)
    if not path.is_relative_to(source):
        return None

    return (PurePosixPath(destination) / path.relative_to(source)).as_posix()


def _follow_links(inputs: dict) -> None:
    """Add the target spelling of every input path or glob that passes through a symbolic link."""
    for link, target in sorted(inputs["links"].items()):
        for path in sorted(inputs["paths"]):
            resolved = _rebase(path, link, target)
            if resolved is not None:
                inputs["paths"].add(resolved)

        for pattern in list(inputs["globs"]):
            resolved = _rebase(pattern, link, target)
            if resolved is not None:
                inputs["globs"].append(resolved)


def _within(directory: str, value: str) -> str | None:
    """Join a relative value to a repository directory; None when the result leaves the repository."""
    path = posixpath.normpath(value if directory == "." else f"{directory}/{value}")
    return None if path == ".." or path.startswith("../") else path


def _add_candidate(inputs: dict, root: Path, directory: Path, value: str) -> None:
    """Record a literal property value that may name a file, relative to its file or to any project."""
    value = value.replace("\\", "/")
    if value.startswith("$(MSBuildProjectDirectory)") and not value.startswith("$(MSBuildProjectDirectory)/"):
        rest = value.removeprefix("$(MSBuildProjectDirectory)")
        if rest and not PROPERTY.search(rest) and not any(character in rest for character in "*?<>|\"\n"):
            for project in inputs["directories"] | {directory.resolve().relative_to(root.resolve()).as_posix()}:
                if project != ".":
                    inputs["candidates"].add((".", project + rest))

        return

    value = value.removeprefix("$(MSBuildThisFileDirectory)").removeprefix("$(MSBuildProjectDirectory)").lstrip("/")
    if not value or PROPERTY.search(value) or any(character in value for character in "*?<>|\"\n"):
        return

    inputs["candidates"].add((directory.resolve().relative_to(root.resolve()).as_posix(), value))


def _add_input(inputs: dict, root: Path, directory: Path, value: str) -> None:
    """Record one item path, resolved from its own file and from every project."""
    value = value.replace("\\", "/")
    this_file = value.startswith("$(MSBuildThisFileDirectory)")
    project_file = value.startswith("$(MSBuildProjectDirectory)")
    # WHY: MSBuildThisFileDirectory includes the final separator, so "$(MSBuildThisFileDirectory)/../x" is still
    # relative; MSBuildProjectDirectory does not, so "$(MSBuildProjectDirectory)Notice.md" continues the directory
    # name itself (src/CoreNotice.md).
    # https://learn.microsoft.com/visualstudio/msbuild/msbuild-reserved-and-well-known-properties
    if project_file and not value.startswith("$(MSBuildProjectDirectory)/") and not PROPERTY.search(
            value.removeprefix("$(MSBuildProjectDirectory)")):
        inputs["projectRelative"].add(GLUED + value.removeprefix("$(MSBuildProjectDirectory)"))
        return

    value = value.removeprefix("$(MSBuildThisFileDirectory)").removeprefix("$(MSBuildProjectDirectory)").lstrip("/")
    if not value:
        return

    # WHY: A path built from another property cannot be resolved without MSBuild; every file whose name matches
    # what is left counts as a build input ("*.md" of "$(DocDir)/**/*.md" matches every Markdown file), and a name
    # that is itself a property matches every file, which can only make more changes full.
    # https://learn.microsoft.com/visualstudio/msbuild/msbuild-items
    if PROPERTY.search(value):
        derived = _derived_name(value)
        if derived is not None:
            inputs["names"].add(derived)
            return

        name = PurePosixPath(value).name
        if PROPERTY.search(name):
            inputs["nameTemplates"].add(value)
        elif name:
            inputs["names"].add(name)

        return

    # WHY: "The Include attribute is a path that is interpreted relative to the project file's folder [...] even if
    # the item is in an imported file such as a .targets file", and a file can be both a project and an import;
    # only $(MSBuildThisFileDirectory) names the folder of the file itself. A literal path is therefore resolved
    # from its own file and from every project, which covers each real resolution.
    # https://learn.microsoft.com/visualstudio/msbuild/msbuild-items
    # https://learn.microsoft.com/visualstudio/msbuild/import-element-msbuild
    if not this_file:
        inputs["projectRelative"].add(value)

    if project_file:
        return

    base = directory.resolve().relative_to(root.resolve()).as_posix()
    if any(character in value for character in "*?"):
        pattern = _within(base, value)
        if pattern is not None:
            inputs["globs"].append(pattern)

        return

    try:
        inputs["paths"].add((directory / value).resolve().relative_to(root.resolve()).as_posix())
    except ValueError:
        return


def _protected(pure: PurePosixPath, generated_index: bool) -> bool:
    """Return whether a path is of a kind that is never documentation."""
    # A generated decision index is exempt from the JSON rule only; every other rule, .github/** first, still holds.
    return any(pure.full_match(pattern) for pattern in NEVER_DOCUMENTATION
               if not (generated_index and pattern == JSON_PATTERN))


def _is_index_entry(entry: object, directory: PurePosixPath, tracked: set[str]) -> bool:
    """Return whether an index entry has the documented form and names a tracked record of its directory."""
    if not isinstance(entry, dict) or set(entry) != INDEX_ENTRY_FIELDS:
        return False

    if (not all(isinstance(entry[field], str) for field in INDEX_TEXT_FIELDS)
            or not all(isinstance(entry[field], list) and all(isinstance(item, str) for item in entry[field])
                       for field in INDEX_LIST_FIELDS)
            or not (entry["superseded_by"] is None or isinstance(entry["superseded_by"], str))):
        return False

    path = entry["path"]
    return (path.lower().endswith(".md") and "/" not in path and "\\" not in path
            and (directory / path).as_posix() in tracked)


def decision_indexes(root: Path, files: list[str], patterns: list[str]) -> set[str]:
    """Return the generated decision indexes below the documentation paths."""
    # WHY: "madr-check index write" generates index.json next to the decision records and "index check" keeps it
    # equal to them, so it changes with every record. Only the documented form counts: schema_version 1, "a reader
    # [...] refuses a schema_version it does not know", and entries with exactly the documented keys whose path is
    # a tracked Markdown record of the same directory. A newer form stays protected until this tool knows it, and
    # so does every other JSON file. https://github.com/kdominic89/madr-check#the-data-index
    tracked = set(files)
    result = set()
    for name in files:
        pure = PurePosixPath(name)
        if (pure.name != INDEX_NAME or _protected(pure, True)
                or not any(pure.full_match(pattern) for pattern in patterns)):
            continue

        path = root / name
        try:
            if path.is_symlink() or path.stat().st_size > MAX_SCANNED_BYTES:
                continue

            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue

        if not isinstance(data, dict) or set(data) != INDEX_FIELDS:
            continue

        version, entries = data["schema_version"], data["decisions"]
        if (type(version) is int and version == 1 and isinstance(entries, list)
                and all(_is_index_entry(entry, pure.parent, tracked) for entry in entries)):
            result.add(name)

    return result


def _build_input(path: str, inputs: dict) -> bool:
    """Keep the same build and link exclusions for documentation and reduced runs."""
    # WHY: A tracked symbolic link can point anywhere, inside or outside the checkout, so a changed link is never
    # documentation, whatever its target.
    name_match, glob_match = inputs.get("nameMatch"), inputs.get("globMatch")
    return (path in inputs["paths"] or path in inputs["linkPaths"]
            or (name_match is not None and name_match.fullmatch(PurePosixPath(path).name) is not None)
            or (glob_match is not None and glob_match.fullmatch(path) is not None)
            or any(directory == "." or path.startswith(f"{directory}/") for directory in inputs["directories"]))


def is_documentation(path: str, patterns: list[str], inputs: dict) -> bool:
    """Return whether a declared document is outside the inputs protected for this change."""
    pure = PurePosixPath(path)
    if _protected(pure, path in inputs.get("decisionIndexes", ())) or _build_input(path, inputs):
        return False

    # WHY: full_match treats "**" as any number of directories, so "docs/**" covers nested files.
    # https://docs.python.org/3/library/pathlib.html#pathlib.PurePath.full_match
    return any(pure.full_match(pattern) for pattern in patterns)


def _changed_modes(root: Path, base: str, head: str) -> dict[str, tuple[bytes, bytes]]:
    """Map both sides of each change to their Git modes, including the absent side of an addition or deletion."""
    if SHA.fullmatch(base) is None or SHA.fullmatch(head) is None:
        raise ScopeError("Base and head must be full object names.")

    # WHY: Raw records include both file modes, so a deleted or replaced symlink still counts as a link.
    # --no-renames gives each changed path its own record, including both sides of a rename.
    # https://git-scm.com/docs/git-diff#_raw_output_format
    completed = subprocess.run(["git", "-C", str(root), "diff", "--raw", "-z", "--no-renames", base, head],
                               capture_output=True, timeout=120, check=False)
    if completed.returncode:
        raise ScopeError(f"Cannot compare {base} with {head}.")

    modes = {}
    fields = completed.stdout.split(b"\0")[:-1]
    for header, raw_path in zip(fields[::2], fields[1::2], strict=True):
        path = raw_path.decode("utf-8")
        old_mode, new_mode, *_ = header[1:].split(b" ")
        modes[path] = old_mode, new_mode

    return modes


def _dashboard_at(root: Path, revision: str) -> dict:
    # WHY: Release qualification replays several trees from one checkout. Reading its current file for
    # either endpoint could hide a changed asset in an earlier step. Both commits and trees support rev:path.
    # https://git-scm.com/docs/gitrevisions
    result = subprocess.run(["git", "-C", str(root), "cat-file", "blob", f"{revision}:{dashboard.CONFIG_PATH}"],
                            capture_output=True, timeout=120, check=False)
    if result.returncode:
        raise ScopeError(f"Cannot read {dashboard.CONFIG_PATH} at {revision}.")

    return dashboard.parse(result.stdout)


def _presentation_change(root: Path, base: str, head: str, modes: tuple[bytes, bytes]) -> bool:
    old, new = modes
    if new not in REGULAR_MODES:
        return False

    try:
        after = _dashboard_at(root, head)
    except dashboard.ConfigError as error:
        raise ScopeError(str(error)) from error

    if old != new:
        return False

    try:
        before = _dashboard_at(root, base)
    except dashboard.ConfigError:
        # An invalid base still needs a way to repair its settings in a full run.
        return False

    if before == after:
        return False

    # WHY: The site selects each report by its ID and asset together. Keep those bindings and every other
    # setting, including link hosts, intact. Only the displayed titles and order may change.
    # docs/workflows/releases.md#repository-reports
    for settings in (before, after):
        if "reports" in settings:
            settings["reports"] = {item["id"]: item["asset"] for item in settings["reports"]}

    return before == after


def _regular_change(old: bytes, new: bytes) -> bool:
    # WHY: A new or removed regular script is in scope. A chmod, symlink or submodule changes
    # how Git checks out the path and must never qualify just because its name ends in .py.
    # https://git-scm.com/docs/git-diff#_raw_output_format
    if old == b"000000":
        return new in REGULAR_MODES

    return old in REGULAR_MODES and new in (old, b"000000")


def classify(root: Path, base: str, head: str) -> dict:
    """Return the scope of the change from base to head, judged by the policy and the tracked files at root."""
    patterns, reduced = load_policy(root)
    modes = _changed_modes(root, base, head)
    paths = sorted(modes)
    links = {path for path, pair in modes.items() if b"120000" in pair}
    presentation = (bool(reduced) and dashboard.CONFIG_PATH in modes
                    and _presentation_change(root, base, head, modes[dashboard.CONFIG_PATH]))

    files = tracked_files(root)

    # WHY: An added, renamed or removed icon can break pack even if the same diff replaces another icon.
    # Keep both groups separate so only existing images can omit plain packaging references.
    images = {path for path, (old, new) in modes.items()
              if old == new and new in REGULAR_MODES and PurePosixPath(path).suffix.lower() in IMAGE_SUFFIXES}
    others = []
    can_reduce = bool(reduced)

    # WHY: The policy is the repository's declaration that nothing reads these paths. It is overruled only by what
    # the tracked files state: a protected file type, a project directory or a build input for this change.
    # Whether a test or script opens a declared document by name is not searched for: words in source text do not
    # say what a program reads, and a repository's tests check its packages, not its documents. Every other event
    # than a pull request is full, and every release run runs every gate again, so a test that reads a document
    # after all fails in the next scheduled, push or release run.
    for image_content, group in ((False, set(paths) - images), (True, images)):
        if not group:
            continue

        inputs = build_inputs(root, files, patterns, changes=paths, image_content=image_content)
        inputs["linkPaths"].update(links)
        if not image_content:
            inputs["decisionIndexes"] = decision_indexes(root, files, patterns)

        for path in group:
            if is_documentation(path, patterns, inputs):
                continue

            others.append(path)
            if not can_reduce:
                continue

            if _build_input(path, inputs):
                can_reduce = False
            elif path == dashboard.CONFIG_PATH:
                can_reduce = presentation
            else:
                can_reduce = (_regular_change(*modes[path])
                              and any(PurePosixPath(path).full_match(pattern) for pattern in reduced))

    others.sort()
    scope = "docs" if patterns and paths and not others else "full"
    if others and can_reduce:
        scope = "reduced"

    return {"scope": scope, "paths": len(paths), "nonDocumentation": others[:20]}


def judge(results: dict, scope: str, skippable: list[str], reduced_skippable: list[str] | None = None) -> list[str]:
    """Require successful jobs except for the skips the caller explicitly allows for this scope."""
    problems = []
    if scope not in SCOPES:
        problems.append(f"Unknown scope {scope!r}.")

    if not isinstance(results, dict) or not results:
        return [*problems, "The gate received no job results."]

    unknown = sorted(set(skippable) - set(results))
    if unknown:
        problems.append(f"Skippable jobs are not needed by the gate: {', '.join(unknown)}.")

    # WHY: A reduced change can also contain documentation, so every check required for docs still applies.
    # Validate both lists even on full runs, before a configuration error can affect the next pull request.
    # docs/workflows/pull-requests.md#reduced-checks
    reduced = set(reduced_skippable or [])
    extra = sorted(reduced - set(skippable))
    if extra:
        problems.append(f"Reduced skips must be skippable for docs too: {', '.join(extra)}.")

    allowed = {"docs": set(skippable), "reduced": reduced}.get(scope, set())
    for name, entry in sorted(results.items()):
        result = entry.get("result") if isinstance(entry, dict) else None
        if result == "success":
            continue

        if result == "skipped" and name in allowed:
            continue

        problems.append(f"{name} ended with {result}.")

    return problems
