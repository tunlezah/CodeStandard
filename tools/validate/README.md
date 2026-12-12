# Checking stdx against the real toolchains

`stdx` reads C, C++, Go and Rust with the Python standard library alone, so that it runs on a machine
with nothing else installed. These checks answer the question that raises: does it read the code the
way the language's own tools do? They are for maintainers. `stdx` never needs them to run.

Point a check at any code, including your own repositories. Nothing in the files is compiled or run;
each tool only tokenizes them.

```sh
python3 tools/validate/check_tokens.py go   /path/to/repo   # needs the go command
python3 tools/validate/check_tokens.py c    /path/to/repo   # needs clang; reads C and C++
python3 tools/validate/check_tokens.py rust /path/to/repo   # needs cargo and the proc-macro2 crate
```

`check_tokens.py` compares every comment, string and character literal, and for Rust every lifetime
and documentation comment, with what the toolchain's tokenizer reports, position by position. It
prints the number of files that agree and the first differences, and exits 1 if any file differs.

```sh
python3 tools/validate/check_structure.py go /path/to/repo   # needs the go command
```

`check_structure.py` compares declarations with the language's own parser: every function with its
receiver, parameters, results and first and last line; every type with its fields or methods; every
constant, variable and import; and which functions are documented.

| Language | Compared with | Result when this was written |
| --- | --- | --- |
| Go | `go/scanner` | 341 of 341 files, 43,074 tokens (`net/http`, `encoding/json`, `os`) |
| C and C++ | clang's raw lexer | 384 of 384 files, 329,587 tokens (CPython headers, ujson, bitarray, kiwisolver) |
| Rust | the tokenizer in `proc-macro2` | 186 of 186 files, 89,341 tokens (anyhow, memchr, serde_json, regex-syntax) |

| Go declarations | `go/parser` | every fact in 1,658 files: 16,552 functions, 4,027 types, 8,972 constants and variables, 4,422 imports. The only differences are 4 receiver names and 1 import path in programs that the Go type checker's own test data keeps invalid on purpose. |

A difference on your code is worth a bug report with the few lines around it: the lexers are the
ground everything else for these languages stands on.

The Rust check builds a small helper that depends on `proc-macro2`. On an air-gapped machine, vendor
that crate and name the directory in a cargo config beside the helper; the other two checks need no
download.
