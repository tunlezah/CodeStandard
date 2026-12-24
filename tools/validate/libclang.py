"""The few calls of libclang that check_structure.py needs, reached through ctypes.

libclang is the shared library that comes with clang (libclang.so, libclang.dylib). Only the
standard library is used to call it; no Python package has to be installed. Set LIBCLANG to
the library's path when it is not found by itself.
"""

import ctypes
import ctypes.util
import glob
import os

FUNCTION, VARIABLE, PARAMETER, STRUCT, UNION, ENUM, FIELD, ENUM_CONSTANT, TYPEDEF = 8, 9, 10, 2, 3, 5, 6, 7, 20
MACRO_DEFINITION, INCLUSION = 501, 503
# C++
CLASS, METHOD, NAMESPACE, LINKAGE_SPEC, CONSTRUCTOR, DESTRUCTOR, CONVERSION = 4, 21, 22, 23, 24, 25, 26
FUNCTION_TEMPLATE, CLASS_TEMPLATE, PARTIAL_SPECIALIZATION, TYPE_ALIAS = 30, 31, 32, 36
TYPE_ALIAS_TEMPLATE, FRIEND, UNEXPOSED_DECL = 601, 603, 1
ACCESS = {1: "public", 2: "protected", 3: "private"}
STORAGE_EXTERN, STORAGE_STATIC = 2, 3
ERROR = 3
DETAILED_PREPROCESSING_RECORD, KEEP_GOING = 0x01, 0x200
CONTINUE = 1
WHERE = (
    "/usr/lib/llvm-*/lib/libclang.so*",
    "/usr/lib/*/libclang-*.so*",
    "/usr/lib64/libclang.so*",
    "/usr/local/opt/llvm/lib/libclang.dylib",
    "/opt/homebrew/opt/llvm/lib/libclang.dylib",
    "/Library/Developer/CommandLineTools/usr/lib/libclang.dylib",
)


class Cursor(ctypes.Structure):
    """CXCursor, passed by value."""

    _fields_ = [("kind", ctypes.c_int), ("xdata", ctypes.c_int), ("data", ctypes.c_void_p * 3)]


class Location(ctypes.Structure):
    """CXSourceLocation, passed by value."""

    _fields_ = [("ptr_data", ctypes.c_void_p * 2), ("int_data", ctypes.c_uint)]


class Range(ctypes.Structure):
    """CXSourceRange, passed by value."""

    _fields_ = [("ptr_data", ctypes.c_void_p * 2), ("begin_int_data", ctypes.c_uint), ("end_int_data", ctypes.c_uint)]


class String(ctypes.Structure):
    """CXString, passed by value."""

    _fields_ = [("data", ctypes.c_void_p), ("private_flags", ctypes.c_uint)]


class RangeList(ctypes.Structure):
    """CXSourceRangeList."""

    _fields_ = [("count", ctypes.c_uint), ("ranges", ctypes.POINTER(Range))]


VISITOR = ctypes.CFUNCTYPE(ctypes.c_int, Cursor, Cursor, ctypes.c_void_p)
SIGNATURES = {
    "clang_createIndex": (ctypes.c_void_p, [ctypes.c_int, ctypes.c_int]),
    "clang_parseTranslationUnit": (
        ctypes.c_void_p,
        [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_char_p), ctypes.c_int, ctypes.c_void_p,
            ctypes.c_uint, ctypes.c_uint,
        ],
    ),
    "clang_disposeTranslationUnit": (None, [ctypes.c_void_p]),
    "clang_getNumDiagnostics": (ctypes.c_uint, [ctypes.c_void_p]),
    "clang_getDiagnostic": (ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_uint]),
    "clang_getDiagnosticSeverity": (ctypes.c_int, [ctypes.c_void_p]),
    "clang_disposeDiagnostic": (None, [ctypes.c_void_p]),
    "clang_getTranslationUnitCursor": (Cursor, [ctypes.c_void_p]),
    "clang_visitChildren": (ctypes.c_uint, [Cursor, VISITOR, ctypes.c_void_p]),
    "clang_getCursorSpelling": (String, [Cursor]),
    "clang_getCursorDisplayName": (String, [Cursor]),
    "clang_getCString": (ctypes.c_char_p, [String]),
    "clang_disposeString": (None, [String]),
    "clang_getCursorLocation": (Location, [Cursor]),
    "clang_getCursorExtent": (Range, [Cursor]),
    "clang_getRangeStart": (Location, [Range]),
    "clang_getRangeEnd": (Location, [Range]),
    "clang_getExpansionLocation": (
        None,
        [
            Location, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint),
        ],
    ),
    "clang_getFileLocation": (
        None,
        [
            Location, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint),
        ],
    ),
    "clang_isCursorDefinition": (ctypes.c_uint, [Cursor]),
    "clang_Cursor_getStorageClass": (ctypes.c_int, [Cursor]),
    "clang_Cursor_isAnonymous": (ctypes.c_uint, [Cursor]),
    "clang_Cursor_getNumArguments": (ctypes.c_int, [Cursor]),
    "clang_Cursor_getArgument": (Cursor, [Cursor, ctypes.c_uint]),
    "clang_getFile": (ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_char_p]),
    "clang_getCursorSemanticParent": (Cursor, [Cursor]),
    "clang_getCursorLexicalParent": (Cursor, [Cursor]),
    "clang_getTemplateCursorKind": (ctypes.c_int, [Cursor]),
    "clang_getCXXAccessSpecifier": (ctypes.c_int, [Cursor]),
    "clang_CXXMethod_isConst": (ctypes.c_uint, [Cursor]),
    "clang_CXXMethod_isVirtual": (ctypes.c_uint, [Cursor]),
    "clang_CXXMethod_isDefaulted": (ctypes.c_uint, [Cursor]),
    "clang_CXXMethod_isPureVirtual": (ctypes.c_uint, [Cursor]),
    "clang_getSkippedRanges": (ctypes.POINTER(RangeList), [ctypes.c_void_p, ctypes.c_void_p]),
    "clang_disposeSourceRangeList": (None, [ctypes.POINTER(RangeList)]),
}


def load():
    """Return libclang with the argument types of the calls set, or stop with what to install."""
    named = os.environ.get("LIBCLANG") or ctypes.util.find_library("clang")
    found = [named] if named else sorted((path for pattern in WHERE for path in glob.glob(pattern)), reverse=True)
    for path in found:
        try:
            lib = ctypes.CDLL(path)
        except OSError:
            continue
        if not hasattr(lib, "clang_createIndex"):  # libclang-cpp is another library
            continue
        for name, (result, arguments) in SIGNATURES.items():
            getattr(lib, name).restype = result
            getattr(lib, name).argtypes = arguments
        return lib
    raise SystemExit(
        "could not load libclang, the library that comes with clang (libclang1 or libclang-dev on Debian, "
        "llvm on Homebrew). Install it, or set LIBCLANG to the path of libclang.so."
    )


def text_of(lib, string):
    """Return a CXString as str and free it."""
    raw = lib.clang_getCString(string)
    lib.clang_disposeString(string)
    return raw.decode("utf-8", errors="replace") if raw else ""


def place(lib, location):
    """Return (line, column) of a location, where the macro that produced it is called if one did."""
    line, column = ctypes.c_uint(), ctypes.c_uint()
    lib.clang_getExpansionLocation(location, None, ctypes.byref(line), ctypes.byref(column), None)
    return line.value, column.value


def written_at(lib, location):
    """Return (file handle, line, column) of a location where the file writes it: in a macro's argument,
    where the argument is written, not where the macro is called."""
    handle, line, column = ctypes.c_void_p(), ctypes.c_uint(), ctypes.c_uint()
    lib.clang_getFileLocation(location, ctypes.byref(handle), ctypes.byref(line), ctypes.byref(column), None)
    return handle.value, line.value, column.value


def file_of(lib, location):
    """Return the handle of the file a location lies in, where the macro that produced it is called."""
    handle = ctypes.c_void_p()
    lib.clang_getExpansionLocation(location, ctypes.byref(handle), None, None, None)
    return handle.value


def children(lib, cursor):
    """Return the cursors directly inside a cursor."""
    found = []

    def visit(child, _parent, _data):
        copy = Cursor()
        ctypes.pointer(copy)[0] = child
        found.append(copy)
        return CONTINUE

    lib.clang_visitChildren(cursor, VISITOR(visit), None)
    return found


def parse(lib, index, path, arguments):
    """Parse one file. Returns (translation unit, number of errors); dispose of the unit when done."""
    raw = [argument.encode() for argument in arguments]
    array = (ctypes.c_char_p * len(raw))(*raw)
    options = DETAILED_PREPROCESSING_RECORD | KEEP_GOING
    unit = lib.clang_parseTranslationUnit(index, str(path).encode(), array, len(raw), None, 0, options)
    if not unit:
        return None, 1
    errors = 0
    for number in range(lib.clang_getNumDiagnostics(unit)):
        diagnostic = lib.clang_getDiagnostic(unit, number)
        errors += lib.clang_getDiagnosticSeverity(diagnostic) >= ERROR
        lib.clang_disposeDiagnostic(diagnostic)
    return unit, errors


def skipped_lines(lib, unit, path):
    """Return [(first line, last line)] of the #if branches the preprocessor did not read in the file."""
    listed = lib.clang_getSkippedRanges(unit, lib.clang_getFile(unit, str(path).encode()))
    spans = []
    if listed:
        for number in range(listed.contents.count):
            found = listed.contents.ranges[number]
            spans.append((place(lib, lib.clang_getRangeStart(found))[0], place(lib, lib.clang_getRangeEnd(found))[0]))
        lib.clang_disposeSourceRangeList(listed)
    return spans
