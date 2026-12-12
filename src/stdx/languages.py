"""What stdx can read in each language without a model. Stages ask here, not the language modules."""

from . import lang_c, lang_cpp, lang_go, lang_rust
from .lang_python import MEASURED as PYTHON_MEASURED, chunk_python, mask_python, measure_python
from .lang_python import import_graph as python_import_graph
from .lexing import TOKENS, code_lines

# languages read by a module with the full set of functions: measure, MEASURED and DECIDED
READERS = {"c": lang_c, "go": lang_go, "rust": lang_rust}


def masked_lines(lang, text):
    """Return the file's lines with comments and literals blanked, column for column.

    None for a language stdx has no lexer for; the caller then has only whole-line comments to go by.
    """
    if lang == "python":
        return mask_python(text)
    if lang in TOKENS:
        return code_lines(text, lang)
    return None


def measured(lang):
    """Return the ids of the questions a script answers for this language."""
    if lang in READERS:
        return READERS[lang].MEASURED
    return PYTHON_MEASURED if lang == "python" else lang_cpp.MEASURED if lang == "cpp" else set()


def decided(lang):
    """Return {question id: reason} for the questions the language itself settles.

    Such a question is not asked of the model and gets no script answer: the code could not have
    been written the other way, so there is no practice to report.
    """
    return READERS[lang].DECIDED if lang in READERS else {}


def repo_context(lang, root, files):
    """Return what the reading of one file needs from the other files of its repo, None for a language
    whose files are read one by one.

    files are the repo's in-scope code files as (path, language) pairs. The result goes to
    measure() with every file of the language.
    """
    if lang in READERS and hasattr(READERS[lang], "repo_context"):
        return READERS[lang].repo_context(root, files)
    return None


def measure(lang, text, path="", context=None):
    """Measure one file by script. Returns the reader's dict, None for a file that cannot be read,
    or False for a language with no reader. context is repo_context() for the file's repo."""
    if lang in READERS and hasattr(READERS[lang], "repo_context"):
        return READERS[lang].measure(text, path, context)
    if lang in READERS:
        return READERS[lang].measure(text, path)
    if lang == "python":
        return measure_python(text)
    return lang_cpp.measure_names(text) if lang == "cpp" else False


def plain_file_name(lang, path):
    """Return the path with the name endings the language's tools give a meaning to removed."""
    return READERS[lang].plain_file_name(path) if hasattr(READERS.get(lang), "plain_file_name") else path


def chunk(lang, text, max_tokens):
    """Split a large file at its declarations. Returns (header_end, spans), or None for a language
    with no reader; the caller then cuts by line count."""
    if lang in READERS and hasattr(READERS[lang], "chunk"):
        return READERS[lang].chunk(text, max_tokens)
    return chunk_python(text, max_tokens) if lang == "python" else None


def has_inner_tests(lang):
    """True for a language whose tests can be written inside a source file, as in a Rust test module."""
    return hasattr(READERS.get(lang), "test_spans")


def test_spans(lang, text):
    """Return the (first line, last line) spans of the test modules inside one source file.

    Empty for a language that keeps its tests in files of their own.
    """
    return READERS[lang].test_spans(text) if has_inner_tests(lang) else []


def import_graph(lang, root, file_imports):
    """Resolve the imports between a repo's own files or packages in one language.

    file_imports maps each file to what it imports, as the reader reported it. Returns
    (edges, cycles, unit), unit naming what a node is ('files', 'modules' or 'packages'), or None for a
    language whose imports stdx cannot resolve.
    """
    if lang == "python":
        return (*python_import_graph(file_imports), "files")
    if lang in READERS and hasattr(READERS[lang], "repo_graph"):
        built = READERS[lang].repo_graph(root, file_imports)
        return (*built, READERS[lang].GRAPH_UNIT) if built else None
    return None


def repo_answers(lang, root, paths):
    """Answer the questions that have one answer for a whole repo or module in this language.

    paths are the repo's in-scope files of the language. Returns [(path, question id, option,
    line, anchor)], the path being the file the answer was read from, such as go.mod.
    """
    if lang in READERS and hasattr(READERS[lang], "repo_answers"):
        return READERS[lang].repo_answers(root, paths)
    return lang_cpp.repo_answers(root, paths) if lang == "cpp" else []
