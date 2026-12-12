"""Cargo manifests: what a Rust repo's Cargo.toml files say. Read with tomllib; nothing is run."""

import re
import tomllib

from .inventory import git, is_git
from .lang_common import tally
from .util import regular_files, safe_read_text, split_lines

DEPENDENCY_TABLES = ("dependencies", "dev-dependencies", "build-dependencies")


def manifests(root, directories):
    """Return {manifest path: (text, parsed table)} for every Cargo.toml at or above the given directories.

    A manifest that is not valid TOML is left out: nothing can be read from it.
    """
    found, checked = {}, set()
    for directory in sorted(directories):
        parts = directory.split("/") if directory else []
        for depth in range(len(parts), -1, -1):
            folder = "/".join(parts[:depth])
            if folder in checked:
                break
            checked.add(folder)
            path = f"{folder}/Cargo.toml".lstrip("/")
            text = safe_read_text(root, path)
            if text is None:
                continue
            try:
                found[path] = (text, tomllib.loads(text))
            except tomllib.TOMLDecodeError:
                continue
    return found


def lock_files(root):
    """Return the paths of the Cargo.lock files a repo keeps.

    In a git checkout those are the ones git tracks: a lock file that a build left behind and
    .gitignore hides is not kept. Elsewhere they are the ones present.
    """
    if is_git(root):
        listed = git(root, "ls-files", "-z", "--", "Cargo.lock", "*/Cargo.lock").split("\0")
    else:
        listed = regular_files(root)
    return {path for path in listed if path.rpartition("/")[2] == "Cargo.lock"}


def dependencies(manifest):
    """Yield (name, requirement) for every dependency a manifest declares, whichever table it stands in."""
    tables = [manifest.get(table) for table in DEPENDENCY_TABLES]
    workspace, targets = manifest.get("workspace"), manifest.get("target")
    if isinstance(workspace, dict):
        tables.append(workspace.get("dependencies"))
    for target in targets.values() if isinstance(targets, dict) else ():
        if isinstance(target, dict):
            tables += [target.get(table) for table in DEPENDENCY_TABLES]
    for table in tables:
        if isinstance(table, dict):
            yield from table.items()


def pinning(requirement):
    """Classify how one dependency's version is fixed: exact, range or unpinned.

    None for a dependency that names no version of its own: a crate of this repo given by path,
    or one whose version the workspace sets. Cargo reads a bare "1.2" as a range up to the next
    major version; only "=1.2.3", or a git revision or tag, is exact.
    """
    if isinstance(requirement, dict):
        if requirement.get("workspace") is True:
            return None
        if "version" not in requirement:
            if "git" in requirement:
                return "exact" if "rev" in requirement or "tag" in requirement else "unpinned"
            return None if "path" in requirement else "unpinned"
        requirement = requirement["version"]
    if not isinstance(requirement, str):
        return None
    version = requirement.strip()
    if version in ("", "*"):
        return "unpinned"
    return "exact" if version.startswith("=") and "," not in version else "range"


def key_line(text, name):
    """Return the number of the line on which a manifest declares a dependency, or 0.

    That is its own table, [dependencies.name], or its key inside a dependencies table. The same
    word as a key of another table, such as a feature of that name, is not the dependency.
    """
    quoted = rf"[\"']?{re.escape(name)}[\"']?"
    own_table = re.compile(rf"\s*\[[^\]]*dependencies\.{quoted}\]")
    key = re.compile(rf"\s*{quoted}\s*[=.]")
    in_dependencies = False
    for number, row in enumerate(split_lines(text), 1):
        if own_table.match(row):
            return number
        if row.lstrip().startswith("["):
            in_dependencies = row.split("#")[0].strip().rstrip("]").endswith("dependencies")
        elif in_dependencies and key.match(row):
            return number
    return 0


def pinning_answers(path, text, manifest):
    """Answer DEP-05 for one manifest: [(path, 'DEP-05', option, line, anchor)].

    The dominant way of pinning is reported alone; a second way is reported when a tenth of the
    dependencies use it. The anchor is the first dependency pinned that way.
    """
    see, answers = tally()
    for name, requirement in dependencies(manifest):
        option = pinning(requirement)
        if option:
            line = key_line(text, name)
            see("DEP-05", option, line, name if line else "")
    return [(path, *answer) for answer in answers()]
