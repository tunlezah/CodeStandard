"""What stdx can read in each language without a model. Stages ask here, not the language modules."""

from . import lang_go
from .lang_c import MEASURED as C_MEASURED, measure_c
from .lang_python import MEASURED as PYTHON_MEASURED, chunk_python, mask_python, measure_python
from .lexing import TOKENS, code_lines

# languages read by a module with the full set of functions: measure, MEASURED and DECIDED
READERS = {"go": lang_go}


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
    return PYTHON_MEASURED if lang == "python" else C_MEASURED if lang in ("c", "cpp") else set()


def decided(lang):
    """Return {question id: reason} for the questions the language itself settles.

    Such a question is not asked of the model and gets no script answer: the code could not have
    been written the other way, so there is no practice to report.
    """
    return READERS[lang].DECIDED if lang in READERS else {}


def measure(lang, text, path=""):
    """Measure one file by script. Returns the reader's dict, None for a file that cannot be read,
    or False for a language with no reader."""
    if lang in READERS:
        return READERS[lang].measure(text, path)
    if lang == "python":
        return measure_python(text)
    return measure_c(text) if lang in ("c", "cpp") else False


def plain_file_name(lang, path):
    """Return the path with the name endings the language's tools give a meaning to removed."""
    return READERS[lang].plain_file_name(path) if lang in READERS else path


def chunk(lang, text, max_tokens):
    """Split a large file at its declarations. Returns (header_end, spans), or None for a language
    with no reader; the caller then cuts by line count."""
    if lang in READERS:
        return READERS[lang].chunk(text, max_tokens)
    return chunk_python(text, max_tokens) if lang == "python" else None
