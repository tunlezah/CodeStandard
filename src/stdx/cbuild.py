"""How a C or C++ project pins the libraries it builds against, read from its build files. Nothing is run.

The files read are the ones a build of the project's own code reads: CMake (CMakeLists.txt, and the
.cmake files of a cmake folder beside one), Meson (meson.build, and the wrap files of the subprojects
folder beside one), Conan, vcpkg, Bazel (MODULE.bazel, WORKSPACE), autoconf (configure.ac) and git
submodules (.gitmodules). Each dependency is classed:

- exact: one version, a commit, a release tag, or a download checked against a hash;
- range: a minimum version, a bracket or a version range;
- unpinned: whatever is installed or current, such as a branch, or a system library asked for by name.

A dependency whose version the build works out, such as a CMake variable that is set two ways, is
left out: the file does not say which version is used. So are the parts of the toolchain a build
asks for by name, such as threads or the Python interpreter.
"""

import ast
import json
import os
import re
from collections import defaultdict
from pathlib import Path

from .lang_common import tally
from .lexing import line_of, line_starts
from .util import regular_files, repo_file, safe_read_text, split_lines

# the build files read in a folder that holds the project's code, or in a folder above one
FOLDER_FILES = (
    "CMakeLists.txt", "meson.build", "conanfile.txt", "conanfile.py", "vcpkg.json", "MODULE.bazel", "WORKSPACE",
    "WORKSPACE.bazel", "configure.ac", "configure.in",
)
# folders beside a CMakeLists.txt whose .cmake files are read with it
CMAKE_FOLDERS = ("cmake", "CMake")
# names a build asks for that are part of the toolchain or the system, not a library with a version to pin
TOOLCHAIN = {
    "appleframeworks", "bison", "blocks", "cudatoolkit", "dl", "doxygen", "flex", "git", "iconv", "intl", "java",
    "jni", "m", "openmp", "perl", "pkgconfig", "python", "python2", "python3", "pythoninterp", "pythonlibs",
    "pythonlibsnew", "sphinx", "swig", "threads",
}

COMMIT = re.compile(r"[0-9a-fA-F]{7,40}")
# a git reference that names a branch: it moves, so it pins nothing
BRANCH_WORD = re.compile(
    r"(?i)(?:^|[-_/.])(?:branch|dev|devel|develop|development|latest|main|master|next|nightly|stable|trunk)(?:$|[-_/.])"
)
MAINTENANCE_BRANCH = re.compile(r"(?i)[-_.]x$")
# a download URL that follows a branch or the latest release
MOVING_URL = re.compile(
    r"(?i)/(?:archive|tarball|zipball|get)/(?:refs/heads/)?(?:main|master|trunk|develop|head)(?:[./]|$)"
    r"|/refs/heads/|/latest(?:/|$)"
)
VERSION_CONSTRAINT = re.compile(r"\s*(>=|<=|==|!=|=|>|<|~=|\^)?\s*(\S.*?)\s*$")

CMAKE_TOKEN = re.compile(
    r"#\[(?P<cq>=*)\[.*?\](?P=cq)\]|#[^\n]*|\"(?:\\.|[^\"\\])*\"|\[(?P<bq>=*)\[.*?\](?P=bq)\]|[()]"
    r"|(?:\\.|[^\s()#\"\\])+",
    re.S,
)
CMAKE_WORD = re.compile(r"[A-Za-z_]\w*")
CMAKE_VARIABLE = re.compile(r"\$\{(\w+)\}")
CMAKE_FETCHERS = {"fetchcontent_declare", "externalproject_add", "cpmaddpackage", "cpmfindpackage", "cpmdeclarepackage"}
FETCH_KEYWORDS = {
    "GITHUB_REPOSITORY", "GITLAB_REPOSITORY", "GIT_REPOSITORY", "GIT_TAG", "HG_REPOSITORY", "HG_TAG", "NAME",
    "SVN_REPOSITORY", "SVN_REVISION", "URI", "URL", "URL_HASH", "URL_MD5", "VERSION",
}
PKG_CONFIG_KEYWORDS = {
    "GLOBAL", "IMPORTED_TARGET", "NO_CMAKE_ENVIRONMENT_PATH", "NO_CMAKE_PATH", "QUIET", "REQUIRED", "STATIC",
}
PKG_CONFIG_SPEC = re.compile(r"([\w.+\-]+?)\s*(?:(>=|<=|=|<|>)\s*(\S+))?")

MESON_TOKEN = re.compile(r"'''.*?'''|'(?:\\.|[^'\\\n])*'|#[^\n]*|[A-Za-z_]\w*|[()\[\],:.]|[^\s\w()\[\],:.']+", re.S)
MESON_STRING = re.compile(r"'(?:\\.|[^'\\\n])*'")
MESON_ASSIGNMENT = re.compile(
    r"(?m)^[ \t]*([A-Za-z_]\w*)[ \t]*=[ \t]*('(?:\\.|[^'\\\n])*'|\[[^\]\n]*\])[ \t]*(?:#.*)?$"
)

CONAN_SECTIONS = {"requires", "tool_requires", "build_requires", "test_requires"}
SUBMODULE = re.compile(r"\s*\[submodule\s+\"([^\"]+)\"\s*\]")
PKG_CHECK = re.compile(r"\bPKG_CHECK_(MODULES(?:_STATIC)?|EXISTS)\s*\(")
SHELL_ASSIGNMENT = re.compile(r"(?m)^[ \t]*([A-Za-z_]\w*)=[\"']?([^\s\"'`$]+)[\"']?[ \t]*$")
M4_DEFINE = re.compile(r"m4_define\(\s*\[([A-Za-z_]\w*)\]\s*,\s*\[([^\]\s]+)\]\s*\)")


def git_ref(ref):
    """Return how a git reference pins: 'exact' for a commit or a release tag, 'unpinned' for a branch."""
    ref = ref.strip()
    if not ref or ref.upper() == "HEAD" or ref.startswith("refs/heads/"):
        return "unpinned"
    ref = ref.removeprefix("refs/tags/")
    if COMMIT.fullmatch(ref):
        return "exact"
    if not any(char.isdigit() for char in ref) or BRANCH_WORD.search(ref) or MAINTENANCE_BRANCH.search(ref):
        return "unpinned"
    return "exact"


def url_pin(url):
    """Return how a download URL pins: 'exact' when its path names a version or a commit, else 'unpinned'."""
    path = re.sub(r"^[A-Za-z][\w+.-]*://[^/]*", "", url.split("?")[0].split("#")[0])
    if MOVING_URL.search(path):
        return "unpinned"
    return "exact" if any(char.isdigit() for char in path) else "unpinned"


def constraints_pin(constraints):
    """Return how a list of version constraints pins: 'exact' when each names one version, 'range' otherwise.

    'unpinned' for an empty list. A constraint is a version with an optional operator in front.
    """
    if not constraints:
        return "unpinned"
    operators = [VERSION_CONSTRAINT.match(constraint).group(1) for constraint in constraints]
    return "exact" if all(op in (None, "=", "==") for op in operators) else "range"


def first_line(value):
    """Return the part of an argument on its first line, cut to 40 characters: a citation's anchor."""
    return value.split("\n", 1)[0][:40]


def cmake_unquote(token):
    """Return a CMake argument without its quotes or brackets."""
    if token.startswith('"'):
        return re.sub(r"\\(.)", r"\1", token[1:-1])
    opened = re.match(r"\[(=*)\[", token)
    return token[len(opened.group()):-len(opened.group())] if opened else token


def cmake_commands(text):
    """Return [(command, [(argument, line)])] for the commands of a CMake file, the command name lowercased.

    Quoted and bracket arguments are given without their quotes. Comments are dropped, and so are the
    parentheses of a group nested in the arguments, such as the ones an if() condition can use.
    """
    starts = line_starts(text)
    out, depth, word, current = [], 0, None, None
    for match in CMAKE_TOKEN.finditer(text):
        token = match.group()
        if token.startswith("#"):
            continue
        if token == "(":
            if depth == 0:
                current = (word.lower(), []) if word else None
            depth, word = depth + 1, None
        elif token == ")":
            depth = max(0, depth - 1)
            if depth == 0 and current is not None:
                out.append(current)
                current = None
        elif depth == 0:
            word = token if CMAKE_WORD.fullmatch(token) else None
        elif current is not None:
            current[1].append((cmake_unquote(token), line_of(starts, match.start())))
    return out


def cmake_variables(commands):
    """Return {name: value} for the CMake variables set to one value, the same wherever they are set.

    A variable set to a list, set two ways or unset has no value here: the build decides it. So has a
    cache variable left empty: whoever builds the project is meant to give it.
    """
    values = defaultdict(set)
    for command, arguments in commands:
        if command != "set" or not arguments:
            continue
        rest = [value for value, _ in arguments[1:]]
        if "CACHE" in rest:
            rest = [value for value in rest[:rest.index("CACHE")] if value]
        if rest and rest[-1] == "PARENT_SCOPE":
            rest = rest[:-1]
        values[arguments[0][0]].add(rest[0] if len(rest) == 1 else None)
    return {name: found.pop() for name, found in values.items() if len(found) == 1 and None not in found}


def expand(value, variables):
    """Return a CMake value with each ${name} replaced by the variable's value, or None when one is not known."""
    for _ in range(5):
        if "$" not in value:
            return value
        if "$ENV{" in value or "$CACHE{" in value:
            return None
        unknown = [name for name in CMAKE_VARIABLE.findall(value) if name not in variables]
        if unknown or not CMAKE_VARIABLE.search(value):
            return None
        value = CMAKE_VARIABLE.sub(lambda match: variables[match.group(1)], value)
    return None


def cpm_uri(uri):
    """Return how a CPM shorthand such as 'gh:fmtlib/fmt#7.1.3' or 'gh:nlohmann/json@3.9.1' pins."""
    spec = re.sub(r"^(?:gh|gl|bb):", "", uri)
    if "#" in spec:
        return git_ref(spec.rpartition("#")[2])
    if "@" in spec.rpartition("/")[2]:
        return "exact" if any(char.isdigit() for char in spec.rpartition("@")[2]) else "unpinned"
    return url_pin(spec) if "://" in spec else "unpinned"


def fetched(command, arguments, variables):
    """Return (option, line, anchor) for one FetchContent, ExternalProject or CPM declaration.

    None when the declaration does not say, such as a tag held in a variable the build works out, or
    a source directory already on disk.
    """
    words = [value for value, _ in arguments]
    if not words:
        return None
    keys = {}
    for index, word in enumerate(words[:-1]):
        if word in FETCH_KEYWORDS:
            keys.setdefault(word, index + 1)
    cpm = command.startswith("cpm")
    named = keys.get("NAME", keys.get("GITHUB_REPOSITORY", keys.get("GITLAB_REPOSITORY", 0)))
    if cpm and ("URI" in keys or words[0] not in FETCH_KEYWORDS):
        index = keys.get("URI", 0)
        uri = expand(words[index], variables)
        if uri is None:
            return None
        option = cpm_uri(uri) if "VERSION" not in keys or "#" in uri or "@" in uri else "exact"
        return option, arguments[index][1], first_line(words[index])
    line, anchor = arguments[named][1], first_line(words[named])

    def value(key):
        return expand(words[keys[key]], variables) if key in keys else ""

    if "URL_HASH" in keys or "URL_MD5" in keys:
        return "exact", line, anchor
    for key, judge in (("GIT_TAG", git_ref), ("HG_TAG", git_ref), ("SVN_REVISION", git_ref), ("URL", url_pin)):
        if key in keys:
            found = value(key)
            return (judge(found), line, anchor) if found is not None else None
    if cpm and "VERSION" in keys:
        return "exact", line, anchor
    if {"GIT_REPOSITORY", "GITHUB_REPOSITORY", "GITLAB_REPOSITORY", "HG_REPOSITORY", "SVN_REPOSITORY"} & set(keys):
        return "unpinned", line, anchor
    return None


def found_package(arguments, variables, own):
    """Return (option, line, anchor) for one find_package() call, or None for the toolchain or the project itself.

    A version is a minimum unless EXACT follows it; no version takes whatever is installed. own holds
    the lowercased names of the repo's CMake projects.
    """
    words = [value for value, _ in arguments]
    if not words or words[0].lower() in TOOLCHAIN or words[0].lower() in own:
        return None
    version = expand(words[1], variables) if len(words) > 1 else ""
    if version is None:
        return None
    if not version[:1].isdigit():
        option = "unpinned"
    else:
        option = "exact" if "EXACT" in words[2:] and "..." not in version else "range"
    return option, arguments[0][1], first_line(words[0])


def pkg_config_modules(arguments, variables, first):
    """Yield (option, line, anchor) for the modules a pkg-config check names, from the argument at first on."""
    for raw, line in arguments[first:]:
        if raw in PKG_CONFIG_KEYWORDS:
            continue
        spec = expand(raw, variables)
        found = PKG_CONFIG_SPEC.fullmatch(spec) if spec is not None else None
        if found is None:
            continue
        option = "unpinned" if not found.group(2) else "exact" if found.group(2) == "=" else "range"
        yield option, line, first_line(raw if "$" in raw else found.group(1))


def cmake_pins(commands, variables, own):
    """Return [(option, line, anchor)] for the dependencies one CMake file declares."""
    out = []
    for command, arguments in commands:
        if command in CMAKE_FETCHERS:
            pin = fetched(command, arguments, variables)
            out += [pin] if pin else []
        elif command == "find_package":
            pin = found_package(arguments, variables, own)
            out += [pin] if pin else []
        elif command in ("pkg_check_modules", "pkg_search_module"):
            out += pkg_config_modules(arguments, variables, 1)
    return out


def meson_tokens(text):
    """Return [(token, line)] for a meson.build file without its comments."""
    starts = line_starts(text)
    return [
        (match.group(), line_of(starts, match.start()))
        for match in MESON_TOKEN.finditer(text)
        if not match.group().startswith("#")
    ]


def meson_string(token):
    """Return the text of a Meson string token, or None for any other token."""
    if token.startswith("'''"):
        return token[3:-3]
    return token[1:-1] if token.startswith("'") else None


def meson_calls(tokens, function):
    """Return [(positional arguments, {keyword: tokens}, line)] for each call of a Meson function.

    A method of the same name, such as python.dependency(), is not a call of the function.
    """
    out = []
    for index, (token, line) in enumerate(tokens[:-1]):
        if token != function or tokens[index + 1][0] != "(" or (index and tokens[index - 1][0] == "."):
            continue
        depth, argument, arguments = 0, [], []
        for inner, inner_line in tokens[index + 1:]:
            if inner in ("(", "["):
                depth += 1
            elif inner in (")", "]"):
                depth -= 1
            if depth == 0:
                break
            if depth == 1 and inner == ",":
                arguments.append(argument)
                argument = []
            elif depth > 1 or inner != "(":
                argument.append((inner, inner_line))
        arguments.append(argument)
        positional = [argument for argument in arguments if argument and not keyword_of(argument)]
        keywords = {keyword_of(argument): argument[2:] for argument in arguments if keyword_of(argument)}
        out.append((positional, keywords, line))
    return out


def keyword_of(argument):
    """Return the keyword of a Meson argument written 'name: value', or None for a positional one."""
    if len(argument) > 2 and argument[1][0] == ":" and re.fullmatch(r"[A-Za-z_]\w*", argument[0][0]):
        return argument[0][0]
    return None


def meson_variables(texts):
    """Return {name: [strings]} for the Meson variables assigned a string or a list of strings in one way only."""
    values = defaultdict(set)
    for text in texts:
        for name, value in MESON_ASSIGNMENT.findall(text):
            strings = tuple(meson_string(found) for found in MESON_STRING.findall(value))
            only_strings = not re.sub(r"[\s,\[\]]", "", MESON_STRING.sub("", value))
            values[name].add(strings if strings and only_strings else None)
    return {name: list(found.pop()) for name, found in values.items() if len(found) == 1 and None not in found}


def meson_constraints(tokens, variables):
    """Return the version constraints of a dependency's version: keyword, or None when they cannot be read."""
    words = [token for token, _ in tokens if token not in ("[", "]", ",")]
    if len(words) == 1 and words[0] in variables:
        return variables[words[0]]
    strings = [meson_string(word) for word in words]
    return strings if strings and None not in strings else None


def meson_pins(text, variables):
    """Return [(option, line, anchor)] for the dependency() calls of one meson.build file."""
    out = []
    for positional, keywords, _ in meson_calls(meson_tokens(text), "dependency"):
        if not positional or len(positional[0]) != 1:
            continue
        token, line = positional[0][0]
        name = meson_string(token)
        if not name or name.lower() in TOOLCHAIN:
            continue
        constraints = meson_constraints(keywords["version"], variables) if "version" in keywords else []
        if constraints is not None:
            out.append((constraints_pin(constraints), line, first_line(name)))
    return out


def wrap_pins(text):
    """Return [(option, line, anchor)] for one Meson wrap file: one entry, or none for a redirect."""
    kind, header, section, keys = None, 0, None, {}
    for number, row in enumerate(split_lines(text), 1):
        stripped = row.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        if stripped.startswith("["):
            section = stripped.strip("[]").strip()
            if kind is None:
                kind, header = section, number
            continue
        key, equals, value = stripped.partition("=")
        if equals and section == kind:
            keys.setdefault(key.strip(), (value.strip(), number))
    if kind == "wrap-file":
        if "source_hash" in keys:
            return [("exact", keys["source_hash"][1], "source_hash")]
        if "source_url" in keys:
            return [(url_pin(keys["source_url"][0]), keys["source_url"][1], "source_url")]
        return []
    if kind in ("wrap-git", "wrap-hg", "wrap-svn"):
        if "revision" in keys:
            revision, line = keys["revision"]
            return [(git_ref(revision), line, first_line(revision) or "revision")]
        return [("unpinned", header, kind)]
    return []


def conan_reference(reference):
    """Return how a Conan reference such as 'zlib/1.3' or 'fmt/[>=10 <11]' pins, or None when it is not one."""
    name, slash, rest = reference.strip().partition("/")
    version = rest.split("@")[0].split("#")[0].strip()
    if not slash or not name or not version:
        return None
    return "range" if version.startswith("[") else "exact"


def conan_text_pins(text):
    """Return [(option, line, anchor)] for the requirements of a conanfile.txt."""
    out, section = [], None
    for number, row in enumerate(split_lines(text), 1):
        stripped = row.strip()
        if stripped.startswith("["):
            section = stripped.strip("[]").strip()
        elif stripped and not stripped.startswith("#") and section in CONAN_SECTIONS:
            option = conan_reference(stripped)
            if option:
                out.append((option, number, first_line(stripped.partition("/")[0])))
    return out


def parsed_python(text):
    """Return the syntax tree of a Python or Starlark file, or None when it cannot be parsed. Nothing is run."""
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


def string_constants(node):
    """Return the string constants of a node that is one string, or a tuple or list of strings."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node]
    if isinstance(node, (ast.Tuple, ast.List)):
        return [item for item in node.elts if isinstance(item, ast.Constant) and isinstance(item.value, str)]
    return []


def conan_python_pins(text):
    """Return [(option, line, anchor)] for the requirements a conanfile.py states as plain strings."""
    tree, out = parsed_python(text), []
    for node in ast.walk(tree) if tree else ():
        found = []
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(target, ast.Name) and target.id in CONAN_SECTIONS for target in targets):
                found = string_constants(node.value)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
            if node.func.attr in CONAN_SECTIONS:
                found = string_constants(node.args[0])
        for constant in found:
            option = conan_reference(constant.value)
            if option:
                out.append((option, constant.lineno, first_line(constant.value.partition("/")[0])))
    return sorted(out, key=lambda pin: pin[1])


def vcpkg_pins(text, configuration):
    """Return [(option, line, anchor)] for the dependencies of a vcpkg.json.

    A version override pins one version; "version>=" is a minimum. A bare name takes the version of
    the registry baseline when the manifest or vcpkg-configuration.json names one, and whatever the
    vcpkg checkout holds when neither does.
    """
    manifest, settings = loaded_json(text), loaded_json(configuration or "{}")
    if not isinstance(manifest, dict):
        return []
    registry = settings.get("default-registry") if isinstance(settings, dict) else None
    baseline = bool(manifest.get("builtin-baseline")) or isinstance(registry, dict) and bool(registry.get("baseline"))
    overrides = manifest.get("overrides") if isinstance(manifest.get("overrides"), list) else []
    pinned = {item.get("name") for item in overrides if isinstance(item, dict)}
    lines = split_lines(text)
    start = next((number for number, row in enumerate(lines) if '"dependencies"' in row), 0)
    out = []
    for item in manifest.get("dependencies") if isinstance(manifest.get("dependencies"), list) else []:
        name = item if isinstance(item, str) else item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name:
            continue
        if name in pinned:
            option = "exact"
        elif isinstance(item, dict) and "version>=" in item:
            option = "range"
        else:
            option = "exact" if baseline else "unpinned"
        line = next((number for number, row in enumerate(lines[start:], start + 1) if f'"{name}"' in row), 0)
        out.append((option, line, first_line(name) if line else ""))
    return out


def loaded_json(text):
    """Return the value a JSON text holds, or None when it is not JSON."""
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def call_keywords(node):
    """Return {keyword: value node} for a call's keyword arguments."""
    return {keyword.arg: keyword.value for keyword in node.keywords if keyword.arg}


def keyword_string(keywords, name):
    """Return a call's keyword argument when it is one string, else ''."""
    node = keywords.get(name)
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def bazel_pins(text):
    """Return [(option, line, anchor)] for the dependencies of a MODULE.bazel or WORKSPACE file.

    A bazel_dep names one version, or takes it from a git or archive override; one replaced by a
    local path is the project's own. An archive is exact with a checksum; a git repository with a
    commit or a tag.
    """
    tree = parsed_python(text)
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)] if tree else []
    calls = [node for node in calls if isinstance(node.func, ast.Name)]
    overrides = {}
    for node in calls:
        keywords = call_keywords(node)
        module = keyword_string(keywords, "module_name")
        if module and node.func.id == "local_path_override":
            overrides[module] = None
        elif module and node.func.id in ("git_override", "archive_override"):
            overrides[module] = "exact" if keyword_string(keywords, "commit") or "integrity" in keywords else None
    out = []
    for node in calls:
        keywords = call_keywords(node)
        name = keyword_string(keywords, "name")
        if not name:
            continue
        option = None
        if node.func.id == "bazel_dep":
            if name in overrides:
                option = overrides[name]
            else:
                option = "exact" if keyword_string(keywords, "version") else "unpinned"
        elif node.func.id in ("http_archive", "http_file", "http_jar"):
            urls = string_constants(keywords["urls"]) if "urls" in keywords else []
            url = urls[0].value if urls else keyword_string(keywords, "url")
            if keyword_string(keywords, "sha256") or keyword_string(keywords, "integrity"):
                option = "exact"
            elif url:
                option = url_pin(url)
        elif node.func.id in ("git_repository", "new_git_repository"):
            ref = keyword_string(keywords, "commit") or keyword_string(keywords, "tag")
            option = git_ref(ref) if ref and not keyword_string(keywords, "branch") else "unpinned"
        if option:
            out.append((option, keywords["name"].lineno, first_line(name)))
    return sorted(out, key=lambda pin: pin[1])


def m4_arguments(text, start):
    """Return [(argument, offset)] for an autoconf macro call whose arguments begin at start.

    Arguments are split at the commas outside [quotes] and nested parentheses; one level of quotes is removed.
    """
    out, depth, quotes, begin = [], 0, 0, start
    for offset in range(start, len(text)):
        char = text[offset]
        if char == "[":
            quotes += 1
        elif char == "]":
            quotes -= 1
        elif quotes == 0 and char == "(":
            depth += 1
        elif quotes == 0 and char in ",)" and depth == 0:
            out.append((text[begin:offset], begin))
            if char == ")":
                return out
            begin = offset + 1
        elif quotes == 0 and char == ")":
            depth -= 1
    return out


def autoconf_pins(text):
    """Return [(option, line, anchor)] for the modules that configure.ac checks for with pkg-config."""
    starts, out = line_starts(text), []
    variables = defaultdict(set)
    for name, value in SHELL_ASSIGNMENT.findall(text) + M4_DEFINE.findall(text):
        variables[name].add(value)
    known = {name: found.pop() for name, found in variables.items() if len(found) == 1}
    for call in PKG_CHECK.finditer(text):
        arguments = m4_arguments(text, call.end())
        index = 0 if call.group(1) == "EXISTS" else 1
        if len(arguments) <= index:
            continue
        spec, offset = arguments[index]
        words = list(re.finditer(r">=|<=|=|<|>|[^\s<>=\[\]]+", spec))
        position = 0
        while position < len(words):
            name = words[position]
            operator = words[position + 1].group() if position + 1 < len(words) else ""
            if operator in (">=", "<=", "=", "<", ">") and position + 2 < len(words):
                version = words[position + 2].group()
                version = known.get(version.strip("${}"), version)
                option = ("exact" if operator == "=" else "range") if version[:1].isdigit() else None
                position += 3
            else:
                option = "unpinned"
                position += 1
            if option and not name.group().startswith("$"):
                out.append((option, line_of(starts, offset + name.start()), first_line(name.group())))
    return out


def submodule_pins(text):
    """Return [(option, line, anchor)] for the submodules of a .gitmodules file: git records each one's commit."""
    return [
        ("exact", number, first_line(found.group(1)))
        for number, row in enumerate(split_lines(text), 1)
        if (found := SUBMODULE.match(row))
    ]


def folder_listing(root, folder, recursive):
    """Return the paths of the files in a folder of the repo; [] when the folder is missing or reached by a link."""
    parts = Path(folder).parts
    if any(part in ("..", os.sep) or Path(root, *parts[:depth + 1]).is_symlink() for depth, part in enumerate(parts)):
        return []
    base = Path(root, folder)
    if not base.is_dir():
        return []
    if recursive:
        return [f"{folder}/{path}" for path in regular_files(base)]
    return sorted(f"{folder}/{entry.name}" for entry in os.scandir(base) if entry.is_file(follow_symlinks=False))


def entry_names(root, folder):
    """Return the names in a folder of the repo as the disk spells them; empty when it cannot be listed."""
    try:
        return set(os.listdir(Path(root, folder)))
    except OSError:
        return set()


def is_finder(path):
    """True for a CMake find module or package configuration file: it searches for a library, it requires none."""
    name = path.rpartition("/")[2]
    return name.startswith("Find") or name.endswith(("Config.cmake", "-config.cmake", "ConfigVersion.cmake"))


def build_files(root, directories):
    """Return the paths of the build files that the code in the given directories is built with, sorted.

    Those are the build files in each directory and the directories above it, the .cmake files of a
    cmake folder beside a CMakeLists.txt (but not its find modules, which search for a library and
    require none), the wrap files of a subprojects folder beside a meson.build, and the repo's .gitmodules.
    """
    found, checked = set(), set()
    for directory in sorted(directories):
        parts = directory.split("/") if directory else []
        for depth in range(len(parts), -1, -1):
            folder = "/".join(parts[:depth])
            if folder in checked:
                break
            checked.add(folder)
            here = {f"{folder}/{name}".lstrip("/") for name in FOLDER_FILES}
            here = {path for path in here if repo_file(root, path) is not None}
            found |= here
            if f"{folder}/CMakeLists.txt".lstrip("/") in here:
                # as the disk spells it: where case is ignored, cmake and CMake are one folder
                for name in sorted(set(CMAKE_FOLDERS) & entry_names(root, folder)):
                    listed = folder_listing(root, f"{folder}/{name}".lstrip("/"), True)
                    found |= {path for path in listed if path.endswith(".cmake") and not is_finder(path)}
            if f"{folder}/meson.build".lstrip("/") in here:
                listed = folder_listing(root, f"{folder}/subprojects".lstrip("/"), False)
                found |= {path for path in listed if path.endswith(".wrap")}
    if repo_file(root, ".gitmodules") is not None:
        found.add(".gitmodules")
    return sorted(found)


def is_cmake(path):
    """True for a CMake file: a CMakeLists.txt or a .cmake module."""
    return path.rpartition("/")[2] == "CMakeLists.txt" or path.endswith(".cmake")


def pinning_answers(root, directories):
    """Answer DEP-05 for the C or C++ code in the given directories: [(path, 'DEP-05', option, line, anchor)].

    Each build file is answered on its own, as a Cargo.toml is: the dominant way of pinning alone,
    and a second way when a tenth of the file's dependencies use it. The anchor is the first
    dependency pinned that way. CMake variables are known across the CMake files read, and Meson
    variables across the meson.build files.
    """
    texts = {}
    for path in build_files(root, directories):
        text = safe_read_text(root, path)
        if text is not None:
            texts[path] = text
    commands = {path: cmake_commands(text) for path, text in texts.items() if is_cmake(path)}
    variables = cmake_variables([command for found in commands.values() for command in found])
    own = {args[0][0].lower() for found in commands.values() for name, args in found if name == "project" and args}
    meson = meson_variables([text for path, text in texts.items() if path.rpartition("/")[2] == "meson.build"])
    out = []
    for path, text in sorted(texts.items()):
        name = path.rpartition("/")[2]
        if path in commands:
            pins = cmake_pins(commands[path], variables, own)
        elif name == "meson.build":
            pins = meson_pins(text, meson)
        elif name.endswith(".wrap"):
            pins = wrap_pins(text)
        elif name == "conanfile.txt":
            pins = conan_text_pins(text)
        elif name == "conanfile.py":
            pins = conan_python_pins(text)
        elif name == "vcpkg.json":
            sibling = f"{path.rpartition('/')[0]}/vcpkg-configuration.json".lstrip("/")
            pins = vcpkg_pins(text, safe_read_text(root, sibling))
        elif name in ("MODULE.bazel", "WORKSPACE", "WORKSPACE.bazel"):
            pins = bazel_pins(text)
        elif name in ("configure.ac", "configure.in"):
            pins = autoconf_pins(text)
        else:
            pins = submodule_pins(text)
        see, answers = tally()
        for option, line, anchor in pins:
            see("DEP-05", option, line, anchor)
        out += [(path, *answer) for answer in answers()]
    return out
