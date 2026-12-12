"""What stdx can read in each language without a model. Stages ask here, not the language modules."""

from .lang_python import mask_python
from .lexing import TOKENS, code_lines


def masked_lines(lang, text):
    """Return the file's lines with comments and literals blanked, column for column.

    None for a language stdx has no lexer for; the caller then has only whole-line comments to go by.
    """
    if lang == "python":
        return mask_python(text)
    if lang in TOKENS:
        return code_lines(text, lang)
    return None
