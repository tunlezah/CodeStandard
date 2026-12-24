"""What libclang and stdx each read in a C++ file, as sets of facts for check_structure.py to compare.

The terms are those of c_structure.py: a name is the one written in the file, a declaration that a
macro call writes whole is in neither list, and what stands in an #if branch that one side did not
read is left out on both. C++ adds:

  - a function's owner is the class it belongs to, written 'Outer::Inner' without template
    arguments; namespaces are not owners. clang knows this from the declaration; stdx from the
    class around a member, or the qualifier of a name defined out of its class;
  - an operator is named as clang names it, 'operator==' or 'operator bool', with spaces left out;
  - a namespace head 'namespace a::b' opens two namespaces on one line;
  - a function template is a function, and a class template a class, struct or union.

Files that clang cannot read without an error are counted and not compared.
"""

import re
import sys
from pathlib import Path

import libclang
from c_structure import IDENTIFIER, MACRO_LINE, READ_FOR_MACROS, include_arguments, within

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "src"))

from stdx import lang_cfamily  # noqa: E402
from stdx.inventory import header_language, languages_beside  # noqa: E402
from stdx.util import regular_files  # noqa: E402

CATEGORIES = (
    "functions", "function owners", "function kinds", "static functions", "const methods", "virtual methods",
    "member access", "function first lines", "parameters", "local variables", "types", "class fields",
    "static members", "enumerators", "typedefs and aliases", "variables", "namespaces", "macros", "includes",
)
FUNCTION_FACTS = (
    "functions", "function owners", "function kinds", "static functions", "const methods", "virtual methods",
    "member access", "function first lines", "parameters",
)
SUFFIXES = (".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx", ".h")
CLASS_KINDS = {libclang.STRUCT: "struct", libclang.CLASS: "class", libclang.UNION: "union", libclang.ENUM: "enum"}
TEMPLATES = (libclang.CLASS_TEMPLATE, libclang.PARTIAL_SPECIALIZATION)
FUNCTION_KINDS = {
    libclang.FUNCTION: "function", libclang.METHOD: "method", libclang.CONSTRUCTOR: "constructor",
    libclang.DESTRUCTOR: "destructor", libclang.CONVERSION: "conversion",
}
SCOPES = (libclang.NAMESPACE, libclang.LINKAGE_SPEC, libclang.UNEXPOSED_DECL)
# the head of an outer template, 'template <typename D>': clang begins a member template defined out of
# its class at the head of the member's own template, stdx at the first
TEMPLATE_HEAD = re.compile(r"\s*template\s*<[^;{]*>\s*$")
# a line of attributes alone, '[[noreturn]]': clang begins the function below it, stdx at it
ATTRIBUTE_LINE = re.compile(r"\s*(?:\[\[[^\]]*\]\]\s*)+$")
# what may follow the name of a variable template: macros that annotate it, then '=', '{', ';' or '['
ANNOTATED_END = re.compile(r"(?:\s*[A-Z][A-Z0-9_]*(?:\s*\([^()]*\))?)*\s*[={;\[]")


def plain(name):
    """Return a function's name as compared: an operator without spaces, anything else as it is."""
    return re.sub(r"\s+", "", name) if name.startswith("operator") else name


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

    def in_main(cursor):
        return libclang.file_of(lib, lib.clang_getCursorLocation(cursor)) == main

    def source_from(cursor, count=2):
        line, column = where(cursor)
        held = b" ".join(lines[line - 1 : line + count - 1])
        return held[column - 1 :].decode("utf-8", errors="replace") if line else ""

    def written_name(cursor):
        """The name as the file writes it where the cursor points; None when a macro call wrote it. A
        class template's constructor is spelled with the template's parameters, which the file does not write."""
        spelled, rest = spelling(cursor), source_from(cursor, 6)
        if kind_of(cursor) in (libclang.CONSTRUCTOR, libclang.DESTRUCTOR) or kind_of(cursor) in CLASS_KINDS:
            spelled = spelled.split("<")[0]
        if kind_of(cursor) == libclang.CONVERSION:  # clang names the type in full: 'operator ns::Type *'
            return plain(rest.split("(")[0]) if rest.startswith("operator") else None
        if cursor.kind == libclang.TYPE_ALIAS_TEMPLATE:  # clang points at 'using'
            rest = re.sub(r"^using\s+", "", rest)
        if spelled.startswith("operator"):
            return plain(spelled) if rest.startswith("operator") else None
        if spelled.startswith("~"):
            word = IDENTIFIER.match(rest.lstrip("~ "))
            return spelled if rest.startswith("~") and word and "~" + word.group() == spelled else None
        word = IDENTIFIER.match(rest)
        if word and word.group() != spelled:  # a name handed to a macro, as in 'NOINLINE(name)', is the name
            built = re.match(rf"{word.group()}\s*\(\s*(?:[A-Za-z_]\w*\s*::\s*)*([A-Za-z_]\w*)\s*\)", rest)
            whole = begins(cursor) == where(cursor)
            return built.group(1) if built and built.group(1) in spelled and not whole else None
        return spelled if word else None

    def name_row(cursor, name):
        """The line the name stands on: below where the cursor points when it is handed to a macro call
        that runs over lines, as Name is when 'ABSL_INTERNAL_C_SYMBOL(' ends the line above it."""
        line, column = where(cursor)
        if not IDENTIFIER.fullmatch(name) or not line:
            return line
        word = re.compile(rf"\b{name}\b")
        for number in range(line, min(line + 6, len(lines) + 1)):
            row = lines[number - 1].decode("utf-8", errors="replace")
            if word.search(row[column - 1 :] if number == line else row):
                return number
        return line

    def text_before(cursor):
        """The text of the cursor's line before where it points."""
        line, column = where(cursor)
        return lines[line - 1][: column - 1].decode("utf-8", errors="replace") if line else ""

    def kind_of(cursor):
        kind = cursor.kind
        return lib.clang_getTemplateCursorKind(cursor) if kind in TEMPLATES + (libclang.FUNCTION_TEMPLATE,) else kind

    def owner_of(cursor):
        """The classes around a declaration, outermost first, joined by '::'."""
        names, parent = [], lib.clang_getCursorSemanticParent(cursor)
        while kind_of(parent) in CLASS_KINDS:
            names.insert(0, spelling(parent))
            parent = lib.clang_getCursorSemanticParent(parent)
        return "::".join(names)

    def header_text(cursor):
        """The text of a function's declaration up to its body or its semicolon."""
        first = begins(cursor)[0]
        last = libclang.place(lib, lib.clang_getRangeEnd(lib.clang_getCursorExtent(cursor)))[0]
        return re.split(r"[{;]", b"\n".join(lines[first - 1 : last]).decode("utf-8", errors="replace"))[0]

    def says_virtual(cursor):
        """True when the declaration's own words make it virtual: a method that overrides one of a base
        class is virtual without them, and a reading of the file alone cannot know it."""
        return bool(re.search(r"\b(?:virtual|override|final)\b", header_text(cursor)))

    def overrides(cursor):
        """True when the declaration's header says 'override'."""
        return bool(re.search(r"\boverride\b", header_text(cursor)))

    def says_static(cursor):
        """True for a function template declared static: libclang gives a template no storage class."""
        if cursor.kind != libclang.FUNCTION_TEMPLATE:
            return False
        (first, column), (last, end) = begins(cursor), where(cursor)
        header = b"\n".join(lines[first - 1 : last]).decode("utf-8", errors="replace")
        return bool(re.search(r"\bstatic\b", header[: len(header) - len(lines[last - 1]) + end - 1]))

    def lexically_in_class(cursor):
        return kind_of(lib.clang_getCursorLexicalParent(cursor)) in CLASS_KINDS

    def member(cursor):
        """True for a member of the class it is written in; a friend defined there is not one."""
        return lexically_in_class(cursor) and kind_of(lib.clang_getCursorSemanticParent(cursor)) in CLASS_KINDS

    def argument_name(cursor):
        """(name, line) of a variable whose whole declaration the file writes in the arguments of a macro
        call, as in 'TRACE(int count = 0)', where clang places it at the call; None for any other, such as
        the 'int32_t w' that 'HASH_FOR_EACH(w, set)' declares in its own body under the name it is given."""
        handle, line, column = libclang.written_at(lib, lib.clang_getCursorLocation(cursor))
        spelled = spelling(cursor)
        held = lines[line - 1].decode("utf-8", errors="replace")[column - 1 :] if handle == main and line else ""
        word = IDENTIFIER.match(held)
        if not (spelled and word and word.group() == spelled):
            return None
        start = lib.clang_getRangeStart(lib.clang_getCursorExtent(cursor))
        # where a declaration begins: in an argument, where the argument is written; in the macro's body,
        # where the macro is called, which is also where clang places it
        return None if libclang.written_at(lib, start)[1:] == libclang.place(lib, start) else (spelled, line)

    def add_locals(cursor):
        for child in libclang.children(lib, cursor):
            if child.kind == libclang.VARIABLE and in_main(child) and written_name(child):
                facts["local variables"].add((written_name(child), where(child)[0]))
            elif child.kind == libclang.VARIABLE and argument_name(child):
                facts["local variables"].add(argument_name(child))
            if child.kind not in FUNCTION_KINDS and child.kind != libclang.FUNCTION_TEMPLATE:
                add_locals(child)

    def add_function(cursor, name):
        kind = FUNCTION_KINDS.get(kind_of(cursor), "function")
        owner = owner_of(cursor)
        if kind == "method" and name.startswith("operator"):
            kind = "operator"
        elif kind == "function":
            kind = "operator" if name.startswith("operator") else "method" if owner else "function"
        key = (owner, name, name_row(cursor, name))
        # '= default' defines a function, though libclang says so only of one the file uses
        defined = bool(lib.clang_isCursorDefinition(cursor) or lib.clang_CXXMethod_isDefaulted(cursor))
        last = libclang.place(lib, lib.clang_getRangeEnd(lib.clang_getCursorExtent(cursor)))[0]
        facts["functions"].add((name, key[2], last if defined else 0, defined))
        facts["function owners"].add(key)
        facts["function kinds"].add((*key, kind))
        if lib.clang_Cursor_getStorageClass(cursor) == libclang.STORAGE_STATIC or says_static(cursor):
            facts["static functions"].add(key)
        if lib.clang_CXXMethod_isConst(cursor):
            facts["const methods"].add(key)
        # 'override' is allowed only on a virtual method; clang cannot tell when the base is a template's parameter
        virtual = lib.clang_CXXMethod_isVirtual(cursor) or overrides(cursor)
        if lexically_in_class(cursor) and says_virtual(cursor) and virtual:
            facts["virtual methods"].add(key)
        if member(cursor):
            facts["member access"].add((*key, libclang.ACCESS.get(lib.clang_getCXXAccessSpecifier(cursor), "")))
        facts["function first lines"].add((*key, begins(cursor)[0]))
        params = [child for child in libclang.children(lib, cursor) if child.kind == libclang.PARAMETER]
        facts["parameters"].add((*key, tuple(written_name(param) for param in params if spelling(param))))
        if defined:
            add_locals(cursor)

    def add_type(cursor, kind, unnamed):
        key = (CLASS_KINDS[kind], "" if unnamed else spelling(cursor), where(cursor)[0])
        facts["types"].add(key)
        children = libclang.children(lib, cursor)
        if kind == libclang.ENUM:
            listed = (written_name(child) for child in children if child.kind == libclang.ENUM_CONSTANT)
            facts["enumerators"].add((*key, tuple(name for name in listed if name)))
            return
        fields = (written_name(child) for child in children if child.kind == libclang.FIELD)
        statics = (written_name(child) for child in children if child.kind == libclang.VARIABLE)
        facts["class fields"].add((*key, tuple(name for name in fields if name)))
        facts["static members"].add((*key, tuple(name for name in statics if name)))
        walk(cursor, inside_class=True)

    def walk(scope, inside_class=False):
        for cursor in libclang.children(lib, scope):
            if not in_main(cursor):
                continue
            kind, row = kind_of(cursor), where(cursor)[0]
            if cursor.kind == libclang.MACRO_DEFINITION:
                behind = source_from(cursor)[len(spelling(cursor)) :][:1]
                facts["macros"].add((spelling(cursor), row, behind == "("))
            elif cursor.kind == libclang.INCLUSION:  # '#include HEADER_MACRO' names no file in the text
                if re.search(r"#\s*include\w*\s*[<\"]", lines[row - 1].decode("utf-8", errors="replace")):
                    facts["includes"].add((libclang.text_of(lib, lib.clang_getCursorDisplayName(cursor)), row))
            elif cursor.kind == libclang.NAMESPACE:  # one a macro opens, as NAMESPACE_BEGIN(name) does, is not counted
                word = IDENTIFIER.match(source_from(cursor))
                if not spelling(cursor) or written_name(cursor):
                    facts["namespaces"].add((spelling(cursor), row))
                elif word and re.search(r"\bnamespace\s*$", text_before(cursor)):
                    facts["namespaces"].add((word.group(), row))  # 'namespace PROJECT_NS {' names it by a macro
                walk(cursor)
            elif cursor.kind == libclang.UNEXPOSED_DECL and spelling(cursor) and written_name(cursor):
                name = written_name(cursor)  # a variable template: libclang does not expose its kind
                if not inside_class and ANNOTATED_END.match(source_from(cursor)[len(name) :]):
                    facts["variables"].add((name, row))
            elif cursor.kind in SCOPES:
                walk(cursor)
            elif kind in CLASS_KINDS and lib.clang_isCursorDefinition(cursor):
                # a type the file writes with no name, 'enum {' or 'typedef struct {', begins with its keyword;
                # clang may call it by the typedef's name
                line, column = begins(cursor)
                held = b" ".join(lines[line - 1 : line + 2])[column - 1 :] if line else b""
                head = held.decode("utf-8", errors="replace")
                unnamed = re.match(r"(?:struct|class|union|enum)(?:\s+(?:class|struct))?\s*(?::[^{;]*)?\{", head)
                instantiated = re.match(r"(?:extern\s+)?template\s+(?:struct|class|union)\b", head)  # no body here
                if (unnamed or written_name(cursor)) and not instantiated:
                    add_type(cursor, kind, bool(unnamed))
            elif kind in FUNCTION_KINDS:
                name = written_name(cursor)
                if name:
                    add_function(cursor, plain(name))
            elif cursor.kind in (libclang.TYPEDEF, libclang.TYPE_ALIAS, libclang.TYPE_ALIAS_TEMPLATE):
                name = written_name(cursor)
                if name:
                    facts["typedefs and aliases"].add((name, row))
            elif cursor.kind == libclang.VARIABLE and not inside_class:
                name = written_name(cursor)
                if name:
                    facts["variables"].add((name, row))
            elif cursor.kind == libclang.FRIEND:
                for inner in libclang.children(lib, cursor):
                    if kind_of(inner) in FUNCTION_KINDS and lib.clang_isCursorDefinition(inner) and written_name(inner):
                        add_function(inner, plain(written_name(inner)))

    walk(lib.clang_getTranslationUnitCursor(unit))
    return facts


def our_facts(found):
    """Return the same {category: set of facts} from stdx's reading of the file."""
    facts = {category: set() for category in CATEGORIES}
    for function in found["functions"]:
        if function["macro"]:
            continue
        name = lang_cfamily_plain(function["name"])
        key = (function["owner"], name, function["name_line"])
        defined = function["body"] is not None or function["special"] == "default"
        facts["functions"].add((name, key[2], function["end"] if defined else 0, defined))
        facts["function owners"].add(key)
        facts["function kinds"].add((*key, function["kind"]))
        if function["static"]:
            facts["static functions"].add(key)
        if function["const"]:
            facts["const methods"].add(key)
        if function["virtual"] or ((function["override"] or function["final"]) and function["access"]):
            facts["virtual methods"].add(key)
        if function["access"] and function["access"] != "unknown":
            facts["member access"].add((*key, function["access"]))
        facts["function first lines"].add((*key, function["line"]))
        facts["parameters"].add((*key, tuple(param for param, _ in function["params"])))
        facts["local variables"].update(function["locals"])
    for kind in found["types"]:
        key = (kind["kind"], kind["name"], kind["name_line"])
        facts["types"].add(key)
        if kind["kind"] == "enum":
            facts["enumerators"].add((*key, tuple(name for name, _ in kind["enumerators"])))
        else:
            facts["class fields"].add((*key, tuple(name for name, _, _ in kind["fields"])))
            facts["static members"].add((*key, tuple(name for name, _, _ in kind["statics"])))
    facts["typedefs and aliases"] = {(typedef["name"], typedef["line"]) for typedef in found["typedefs"]}
    facts["variables"] = {(value["name"], value["line"]) for value in found["values"]}
    for space in found["namespaces"]:
        facts["namespaces"].update((word, space["line"]) for word in (space["name"].split("::") or [""]))
    facts["macros"] = {(macro["name"], macro["line"], macro["kind"] == "function") for macro in found["macros"]}
    facts["includes"] = {(include["path"], include["line"]) for include in found["includes"]}
    return facts


def lang_cfamily_plain(name):
    """Return one of stdx's function names as compared: see plain()."""
    return plain(name)


def settle(theirs, found, code_lines, skipped):
    """Bring clang's facts to stdx's terms where the two say the same thing differently.

    A function may begin above the line clang reports, on lines that hold macro names alone,
    attributes alone or the heads of outer templates, with directives among them, or at an
    attribute that runs over several lines to the one clang reports; a parameter
    whose name a macro writes may have any name, and parameters that a macro writes whole,
    'Run(int closure DEBUG_ARGS)', are in neither list; the access of a member below a macro call in its
    class is unknown, as the macro may write a label; a member under an #if branch clang did not
    read is stdx's alone, and so is the end of a body that closes in one.
    """
    functions = {(f["owner"], plain(f["name"]), f["name_line"]): f for f in found["functions"] if not f["macro"]}

    def unseen(number):
        row = code_lines[number - 1]
        return bool(MACRO_LINE.match(row)) or row.lstrip().startswith("#") or within(number, skipped)

    ends = {(plain(f["name"]), f["name_line"]): f["end"] for f in found["functions"] if f["body"] is not None}
    for fact in list(theirs["functions"]):  # a body that closes in an #if branch clang did not read
        end = ends.get(fact[:2])
        if fact[3] and end is not None and end != fact[2] and within(end, skipped):
            theirs["functions"].discard(fact)
            theirs["functions"].add((fact[0], fact[1], end, True))
    for fact in list(theirs["function first lines"]):
        function = functions.get(fact[:3])
        if function and fact[3] != function["line"]:
            low, high = sorted((fact[3], function["line"]))
            above = (code_lines[number - 1] for number in range(low, high))
            heads = function["line"] < fact[3] and all(
                TEMPLATE_HEAD.match(row) or ATTRIBUTE_LINE.match(row) or MACRO_LINE.match(row)
                or row.lstrip().startswith("#") for row in above
            )
            # an attribute over several lines, '[[deprecated(' to ')]] inline void': clang begins where it closes
            opened = "".join(code_lines[number - 1] for number in range(low, high)).lstrip()
            heads = heads or (function["line"] < fact[3] and opened.startswith("[[") and "]]" not in opened
                              and "]]" in code_lines[fact[3] - 1])
            if fact[3] == function["lead"] or heads or all(unseen(number) for number in range(low, high)):
                theirs["function first lines"].discard(fact)
                theirs["function first lines"].add((*fact[:3], function["line"]))
    unknown = {(f["owner"], plain(f["name"]), f["name_line"]) for f in found["functions"] if f["access"] == "unknown"}
    theirs["member access"] = {fact for fact in theirs["member access"] if fact[:3] not in unknown}
    types = {(kind["kind"], kind["name_line"]): kind for kind in found["types"]}
    member_lists = (("enumerators", "enumerators"), ("class fields", "fields"), ("static members", "statics"))
    for category, members in member_lists:
        for fact in list(theirs[category]):  # a member under an #if that clang did not read
            mine = types.get((fact[0], fact[2]))
            if mine is not None:
                read_by_clang = tuple(member[0] for member in mine[members] if not within(member[-1], skipped))
                if read_by_clang == fact[3]:
                    theirs[category].discard(fact)
                    theirs[category].add((*fact[:3], tuple(member[0] for member in mine[members])))
    for fact in list(theirs["parameters"]):
        function, names = functions.get(fact[:3]), fact[3]
        ours = tuple(name for name, _ in function["params"]) if function else ()
        same = len(names) == len(ours) and all(a in (None, b) for a, b in zip(names, ours))
        if function and None in names and (same or tuple(name for name in names if name is not None) == ours):
            theirs["parameters"].discard(fact)
            theirs["parameters"].add((*fact[:3], ours))


def compared(lib, index, path, text, arguments, shared):
    """Return (their facts, our facts) for one file, or 'unreadable' or 'errors' when it is not compared."""
    found = lang_cfamily.scan(text, "cpp", shared)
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
    settle(theirs, found, lang_cfamily.mask(text, "cpp").splitlines(), skipped)
    for category in CATEGORIES:
        at = 1 if category in ("functions", "local variables", "typedefs and aliases", "variables", "namespaces",
                               "macros", "includes") else 2
        theirs[category] = {fact for fact in theirs[category] if not within(fact[at], found["left_out"])}
        ours[category] = {fact for fact in ours[category] if not within(fact[at], skipped)}
    return theirs, ours


def rows(paths, extra):
    """Yield (path, their facts, our facts) for the C++ files under the paths that both sides can read.

    extra are more arguments for clang. A .h file is compared when stdx's inventory takes it for C++.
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
                includes[rel], bodies[rel] = lang_cfamily.shared_view(source, "cpp")
        edges = lang_cfamily.include_edges(includes, list(includes))
        for rel in listed:
            path = root / rel
            if path.suffix not in SUFFIXES or path.is_symlink() or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if path.suffix == ".h" and header_language(text, beside[rel.rpartition("/")[0]]) != "cpp":
                continue
            arguments = ["-x", "c++", "-std=c++20", "-ferror-limit=0", "-w", *include_arguments(root, path), *extra]
            result = compared(lib, index, path, text, arguments, lang_cfamily.macros_in_reach(rel, edges, bodies))
            if isinstance(result, str):
                left[result] += 1
            else:
                left["compared"] += 1
                yield str(path), *result
    print(f"   compared: {left['compared']} files")
    print(f"   not compared: {left['errors']} files clang reports an error in without the build's own flags")
    print(f"   not read by stdx: {left['unreadable']} files in which a bracket has no partner")
