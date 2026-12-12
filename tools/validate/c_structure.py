"""What libclang and stdx each read in a C file, as sets of facts for check_structure.py to compare.

clang reads a file the way one build does: its macros are expanded and one branch of every #if
is taken. stdx reads the file as it was written. The two are brought to the same terms here:

  - a name is the one written in the file, also where a macro renames it or builds it from an
    argument, as PRIVATE(name) does; a declaration that a macro call writes whole is in neither list;
  - what stands in an #if branch that the other side did not read is left out on both sides;
  - a parameter whose name comes out of a macro has any name;
  - a function may begin above the line clang reports, on lines that hold macro names alone or
    an attribute under an #if that the build did not take.

Files that clang cannot read without an error, because a header of the build is missing, are
counted and not compared: what clang reports for them is a guess.
"""

import re
import sys
from pathlib import Path

import libclang

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "src"))

from stdx import lang_cfamily  # noqa: E402
from stdx.inventory import header_language, languages_beside  # noqa: E402
from stdx.util import regular_files  # noqa: E402

CATEGORIES = (
    "functions", "static functions", "function first lines", "parameters", "local variables", "types",
    "struct fields", "enumerators", "typedefs", "variables", "macros", "includes",
)
FUNCTION_FACTS = ("functions", "static functions", "function first lines", "parameters")
TYPE_FACTS = ("types", "struct fields", "enumerators")
TAGS = {libclang.STRUCT: "struct", libclang.UNION: "union", libclang.ENUM: "enum"}
# files whose macros and includes say what a macro means in the file that is compared
READ_FOR_MACROS = (".c", ".h", ".inc", ".def", ".inl", ".cc", ".cpp", ".cxx", ".hpp", ".hh")
IDENTIFIER = re.compile(r"[A-Za-z_]\w*")
MACRO_LINE = re.compile(r"\s*(?:[A-Z_][A-Z0-9_]*\s*(?:\(.*\))?\s*)*$")


def their_facts(lib, unit, path, text):
    """Return {category: set of facts} for what libclang finds in the file a translation unit was made from."""
    lines = text.encode("utf-8", errors="replace").splitlines()
    main = lib.clang_getFile(unit, str(path).encode())
    facts = {category: set() for category in CATEGORIES}

    def where(cursor):
        return libclang.place(lib, lib.clang_getCursorLocation(cursor))

    def begins(cursor):
        return libclang.place(lib, lib.clang_getRangeStart(lib.clang_getCursorExtent(cursor)))

    def spelling(cursor):
        return libclang.text_of(lib, lib.clang_getCursorSpelling(cursor))

    def source_from(cursor):
        line, column = where(cursor)
        return b" ".join(lines[line - 1 : line + 1])[column - 1 :].decode("utf-8", errors="replace") if line else ""

    def source_name(cursor):
        """The name the file gives what the cursor declares; None when a macro call wrote the declaration."""
        spelled, rest = spelling(cursor), source_from(cursor)
        match = IDENTIFIER.match(rest)
        if not match or match.group() == spelled:
            return spelled if match else None
        word, constant = match.group(), cursor.kind == libclang.ENUM_CONSTANT
        whole = begins(cursor) == where(cursor) and not constant
        built = re.match(rf"{word}\s*\(\s*([A-Za-z_]\w*)\s*\)", rest)
        if built and built.group(1) in spelled:
            return None if whole else ("?" if constant else "") + built.group(1)
        if cursor.kind == libclang.FUNCTION:
            return None if whole else word
        return word if (spelled.startswith(word) or spelled.endswith(word)) and not whole else None

    def plain_name(cursor):
        """The cursor's name when the file holds it where the cursor points, else None."""
        word = IDENTIFIER.match(source_from(cursor))
        return word.group() if word and word.group() == spelling(cursor) else None

    def add_locals(cursor):
        for child in libclang.children(lib, cursor):
            if child.kind == libclang.VARIABLE and plain_name(child):
                facts["local variables"].add((plain_name(child), where(child)[0]))
            if child.kind != libclang.FUNCTION:
                add_locals(child)

    def add_function(cursor, name):
        key = (name, where(cursor)[0])
        defined = bool(lib.clang_isCursorDefinition(cursor))
        last = libclang.place(lib, lib.clang_getRangeEnd(lib.clang_getCursorExtent(cursor)))[0]
        facts["functions"].add((*key, last if defined else 0, defined))
        if lib.clang_Cursor_getStorageClass(cursor) == libclang.STORAGE_STATIC:
            facts["static functions"].add(key)
        facts["function first lines"].add((*key, begins(cursor)[0]))
        count = max(lib.clang_Cursor_getNumArguments(cursor), 0)
        given = [lib.clang_Cursor_getArgument(cursor, number) for number in range(count)]
        named = [argument for argument in given if spelling(argument)]
        facts["parameters"].add((*key, tuple(plain_name(argument) for argument in named)))
        if defined:
            add_locals(cursor)

    def add_type(cursor):
        word = IDENTIFIER.match(source_from(cursor))
        tag = "" if not word or word.group() in TAGS.values() else source_name(cursor) or ""
        key = (TAGS[cursor.kind], tag, begins(cursor)[0])
        members = [(child, source_name(child)) for child in libclang.children(lib, cursor)]
        facts["types"].add(key)
        if cursor.kind == libclang.ENUM:
            listed = (name for child, name in members if child.kind == libclang.ENUM_CONSTANT and name)
            facts["enumerators"].add((*key, tuple(listed)))
        else:
            listed = (name for child, name in members if child.kind == libclang.FIELD and name)
            facts["struct fields"].add((*key, tuple(listed)))

    for cursor in libclang.children(lib, lib.clang_getTranslationUnitCursor(unit)):
        if libclang.file_of(lib, lib.clang_getCursorLocation(cursor)) != main:
            continue
        kind, row = cursor.kind, where(cursor)[0]
        if kind == libclang.MACRO_DEFINITION:
            behind = source_from(cursor)[len(spelling(cursor)) :][:1]
            facts["macros"].add((spelling(cursor), row, behind == "("))
        elif kind == libclang.INCLUSION:
            facts["includes"].add((libclang.text_of(lib, lib.clang_getCursorDisplayName(cursor)), row))
        elif kind in TAGS and lib.clang_isCursorDefinition(cursor) and written_tag(lines, begins(cursor), TAGS[kind]):
            add_type(cursor)
        elif kind in (libclang.FUNCTION, libclang.TYPEDEF, libclang.VARIABLE):
            name = source_name(cursor)
            if name and kind == libclang.FUNCTION:
                add_function(cursor, name)
            elif name and kind == libclang.TYPEDEF:
                facts["typedefs"].add((name, row))
            elif name:
                storage = lib.clang_Cursor_getStorageClass(cursor)
                static, extern = storage == libclang.STORAGE_STATIC, storage == libclang.STORAGE_EXTERN
                facts["variables"].add((name, row, static, extern))
    return facts


def written_tag(lines, begin, keyword):
    """True when struct, union or enum stands in the file where a type begins: a macro did not write the type."""
    line, column = begin
    return 0 < line <= len(lines) and lines[line - 1][column - 1 :].startswith(keyword.encode())


def our_facts(found):
    """Return the same {category: set of facts} from stdx's reading of the file."""
    facts = {category: set() for category in CATEGORIES}
    for function in found["functions"]:
        if function["macro"]:
            continue
        key = (function["name"], function["name_line"])
        defined = function["body"] is not None
        facts["functions"].add((*key, function["end"] if defined else 0, defined))
        if function["static"]:
            facts["static functions"].add(key)
        facts["function first lines"].add((*key, function["line"]))
        facts["parameters"].add((*key, tuple(name for name, _ in function["params"])))
        facts["local variables"].update(function["locals"])
    for kind in found["types"]:
        key = (kind["kind"], kind["name"], kind["line"])
        facts["types"].add(key)
        if kind["kind"] == "enum":
            facts["enumerators"].add((*key, tuple(name for name, _ in kind["enumerators"])))
        else:
            facts["struct fields"].add((*key, tuple(name for name, _, _ in kind["fields"])))
    facts["typedefs"] = {(typedef["name"], typedef["line"]) for typedef in found["typedefs"]}
    facts["variables"] = {(v["name"], v["line"], v["static"], v["extern"]) for v in found["values"]}
    facts["macros"] = {(macro["name"], macro["line"], macro["kind"] == "function") for macro in found["macros"]}
    facts["includes"] = {(include["path"], include["line"]) for include in found["includes"]}
    return facts


def within(line, spans):
    """True when a line lies in one of the (first, last) spans."""
    return any(first <= line <= last for first, last in spans)


def replace(facts, old, new):
    """Put one fact in the place of another in a set."""
    facts.discard(old)
    facts.add(new)


def settle_functions(theirs, found, code_lines, skipped):
    """Bring clang's facts about functions to stdx's terms where the two say the same thing differently."""

    def unseen(number):
        """True for a line clang takes no declaration from: macro names, a directive, an #if branch not read."""
        row = code_lines[number - 1]
        return bool(MACRO_LINE.match(row)) or row.lstrip().startswith("#") or within(number, skipped)

    functions = {(f["name"], f["name_line"]): f for f in found["functions"] if not f["macro"]}
    for name, row in {fact[:2] for fact in theirs["functions"]}:  # a name on the line below the macro that builds it
        if (name, row) not in functions and (name, row + 1) in functions:
            for category in FUNCTION_FACTS:
                for fact in [fact for fact in theirs[category] if fact[:2] == (name, row)]:
                    replace(theirs[category], fact, (name, row + 1, *fact[2:]))
    for fact in list(theirs["parameters"]):
        function, theirs_names = functions.get(fact[:2]), fact[2]
        ours_names = tuple(name for name, _ in function["params"]) if function else ()
        hidden = theirs_names and set(theirs_names) == {None}
        same = len(theirs_names) == len(ours_names) and all(a in (None, b) for a, b in zip(theirs_names, ours_names))
        if function and None in theirs_names and (hidden or same):
            replace(theirs["parameters"], fact, (*fact[:2], ours_names))
    for fact in list(theirs["function first lines"]):
        function = functions.get(fact[:2])
        if function and fact[2] != function["line"]:
            low, high = sorted((fact[2], function["line"]))
            if fact[2] == function["lead"] or all(unseen(number) for number in range(low, high)):
                replace(theirs["function first lines"], fact, (*fact[:2], function["line"]))


def settle_members(theirs, found, skipped):
    """Bring clang's lists of fields and enumerators to stdx's terms.

    An enumerator that a macro builds from its argument, marked '?', counts when stdx lists it
    too. A member under an #if that clang did not read is taken out of stdx's list.
    """
    types = {(kind["kind"], kind["line"]): kind for kind in found["types"]}
    for category, members in (("enumerators", "enumerators"), ("struct fields", "fields")):
        for fact in list(theirs[category]):
            mine = types.get((fact[0], fact[2]))
            if mine is None:
                continue
            ours_names = tuple(member[0] for member in mine[members])
            theirs_names = tuple(name.lstrip("?") for name in fact[3] if name[:1] != "?" or name[1:] in ours_names)
            read_by_clang = tuple(member[0] for member in mine[members] if not within(member[-1], skipped))
            replace(theirs[category], fact, (*fact[:3], ours_names if theirs_names == read_by_clang else theirs_names))


def compared(lib, index, path, text, arguments, shared):
    """Return (their facts, our facts) for one file, or a word saying why it is not compared:
    'unreadable' when stdx finds a bracket without a partner, 'errors' when clang reports an error."""
    found = lang_cfamily.scan(text, "c", shared)
    if not found["balanced"]:
        return "unreadable"
    unit, errors = libclang.parse(lib, index, path, arguments)
    if errors:
        if unit:
            lib.clang_disposeTranslationUnit(unit)
        return "errors"
    theirs, ours = their_facts(lib, unit, path, text), our_facts(found)
    skipped = libclang.skipped_lines(lib, unit, path)
    lib.clang_disposeTranslationUnit(unit)
    settle_functions(theirs, found, lang_cfamily.mask(text, "c").splitlines(), skipped)
    settle_members(theirs, found, skipped)
    for category in CATEGORIES:
        at = 2 if category in TYPE_FACTS else 1
        theirs[category] = {fact for fact in theirs[category] if not within(fact[at], found["left_out"])}
        ours[category] = {fact for fact in ours[category] if not within(fact[at], skipped)}
    return theirs, ours


def include_arguments(root, path):
    """Return -I flags for every folder from the file's own up to the root, and for an include folder in each."""
    flags = []
    for parent in [path.parent, *path.parent.parents]:
        flags += [f"-I{parent}", f"-I{parent / 'include'}"]
        if parent == root:
            break
    return flags


def rows(paths, extra):
    """Yield (path, their facts, our facts) for the C files under the paths that both sides can read.

    extra are more arguments for clang, such as -I and -D flags of the build. A header is
    compared when stdx's inventory takes it for C.
    """
    lib = libclang.load()
    index = lib.clang_createIndex(0, 0)
    left = {"unreadable": 0, "errors": 0, "compared": 0}
    for root in map(Path, paths):
        root = root.resolve()
        listed = regular_files(root) if root.is_dir() else [root.name]
        root = root if root.is_dir() else root.parent
        beside = languages_beside(root, listed)
        includes, bodies = {}, {}
        for rel in listed:
            if rel.endswith(READ_FOR_MACROS) and (root / rel).is_file():
                source = (root / rel).read_text(encoding="utf-8", errors="replace")
                includes[rel], bodies[rel] = lang_cfamily.shared_view(source, "c")
        edges = lang_cfamily.include_edges(includes, list(includes))
        for rel in listed:
            path = root / rel
            if path.suffix not in (".c", ".h") or path.is_symlink() or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if path.suffix == ".h" and header_language(text, beside[rel.rpartition("/")[0]]) != "c":
                continue
            arguments = ["-x", "c", "-std=gnu17", "-ferror-limit=0", "-w", *include_arguments(root, path), *extra]
            result = compared(lib, index, path, text, arguments, lang_cfamily.macros_in_reach(rel, edges, bodies))
            if isinstance(result, str):
                left[result] += 1
            else:
                left["compared"] += 1
                yield str(path), *result
    print(f"   compared: {left['compared']} files")
    print(f"   not compared: {left['errors']} files clang reports an error in without the build's own flags")
    print(f"   not read by stdx: {left['unreadable']} files in which a bracket has no partner")
