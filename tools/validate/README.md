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
python3 tools/validate/check_structure.py go   /path/to/repo   # needs the go command
python3 tools/validate/check_structure.py rust /path/to/repo   # needs cargo and the syn crate
```

`check_structure.py` compares declarations with the language's own parser. For Go: every function with
its receiver, parameters, results and first and last line; every type with its fields or methods; every
constant, variable and import; and which functions are documented. For Rust: every function with its
visibility, parameters and the item it sits in; which functions are documented and which are tests;
every struct, enum, union and trait with its fields, variants and derives; constants, statics, modules,
impl blocks with their trait, every path a `use` brings in, macros and crate attributes.

| Language | Compared with | Result when this was written |
| --- | --- | --- |
| Go | `go/scanner` | 341 of 341 files, 43,074 tokens (`net/http`, `encoding/json`, `os`) |
| C and C++ | clang's raw lexer | 384 of 384 files, 329,587 tokens (CPython headers, ujson, bitarray, kiwisolver) |
| Rust | the tokenizer in `proc-macro2` | 418 of 418 files, 123,662 tokens (anyhow, memchr, serde, serde_json, regex-syntax, syn, proc-macro2, quote and five more crates) |

| Go declarations | `go/parser` | every fact in 1,658 files: 16,552 functions, 4,027 types, 8,972 constants and variables, 4,422 imports. The only differences are 4 receiver names and 1 import path in programs that the Go type checker's own test data keeps invalid on purpose. |

| Rust declarations | `syn` | every fact in the same 418 files: 9,530 functions with their visibility and parameters, 998 test functions, 1,061 types, 724 struct fields, 3,630 impl blocks, 4,361 use paths, 926 constants and statics, 460 modules, 258 macros. No differences. |

A difference on your code is worth a bug report with the few lines around it: the lexers are the
ground everything else for these languages stands on.

The Rust checks build a small helper that depends on `proc-macro2` and `syn`. On an air-gapped machine,
vendor those crates and name the directory in a cargo config beside the helper; the Go and C checks need
no download.

What the Rust reader leaves alone on purpose: inside a macro call it reads functions and nothing else,
because a macro's arguments are tokens, not items (`forward_to_deserialize_any! { struct enum }` declares
no type). `syn` does not look inside macro calls at all, so those functions are compared by neither side.
