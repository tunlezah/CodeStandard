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
python3 tools/validate/check_structure.py c    /path/to/repo   # needs libclang, the library clang ships
python3 tools/validate/check_structure.py cpp  /path/to/repo   # needs libclang
```

`check_structure.py` compares declarations with the language's own parser. For Go: every function with
its receiver, parameters, results and first and last line; every type with its fields or methods; every
constant, variable and import; and which functions are documented. For Rust: every function with its
visibility, parameters and the item it sits in; which functions are documented and which are tests;
every struct, enum, union and trait with its fields, variants and derives; constants, statics, modules,
impl blocks with their trait, every path a `use` brings in, macros and crate attributes. For C: every
function with its first and last line, its parameters, whether it is static, and its local variables;
every struct, union and enum with its fields and constants; typedefs, file-level variables with their
storage, macros and includes. For C++, the same and what C++ adds: each function's class, its kind
(function, method, constructor, destructor, conversion), its access and whether it is `const` or
`virtual`; each class's fields and static members; aliases written with `using`; and namespaces.

The C and C++ checks differ from the other two in one way. clang reads a file as one build does, with the
macros expanded and one branch of each `#if` taken, and `stdx` reads it as it was written. So a name is
compared as the file spells it, what stands in a branch the other side did not read is left out, and a
declaration that a macro call writes whole is in neither list. A file that clang cannot read without an
error, because a header of the build is missing, is counted and not compared. Flags after `--` go to clang:

```sh
python3 tools/validate/check_structure.py c /path/to/repo -- -I/usr/include/python3.12 -DHAVE_CONFIG_H
```

Give each repository as a path of its own: a macro means what the files a file includes say it means,
and includes are resolved inside the path.

| Language | Compared with | Result when this was written |
| --- | --- | --- |
| Go | `go/scanner` | 341 of 341 files, 43,074 tokens (`net/http`, `encoding/json`, `os`) |
| C and C++ | clang's raw lexer | 8,098 of 8,098 files, 1,327,430 tokens (CPython 3.13's headers, ujson, bitarray, kiwisolver, hiredis, lz4, brotli, zstd, cffi, psutil, uWSGI, greenlet, pybind11, ninja, matplotlib, llama.cpp, ONNX, pyzmq, PyGObject, gRPC core and the abseil, RE2, upb, BoringSSL, zlib, c-ares and xxHash it vendors) |
| Rust | the tokenizer in `proc-macro2` | 418 of 418 files, 123,662 tokens (anyhow, memchr, serde, serde_json, regex-syntax, syn, proc-macro2, quote and five more crates) |
| Go declarations | `go/parser` | every fact in 1,658 files: 16,552 functions, 4,027 types, 8,972 constants and variables, 4,422 imports. The only differences are 4 receiver names and 1 import path in programs that the Go type checker's own test data keeps invalid on purpose. |
| Rust declarations | `syn` | every fact in the same 418 files: 9,530 functions with their visibility and parameters, 998 test functions, 1,061 types, 724 struct fields, 3,630 impl blocks, 4,361 use paths, 926 constants and statics, 460 modules, 258 macros. No differences. |
| C declarations | libclang | 660 of 1,116 files, the ones clang reads without the build's flags (hiredis, lz4, brotli, zstd, cffi, psutil, uwsgi, zlib, c-ares, upb, BoringSSL's headers): 13,239 functions with their lines and parameters, 17,332 local variables, 986 types, 760 field lists, 226 constant lists, 941 typedefs, 10,040 macros and 2,460 includes, all the same. 243 of 5,221 static functions and the `extern` of 15 of 803 variables differ: each stands behind a macro with two definitions, and which one holds is the build's choice. No file is left unread. |
| C++ declarations | libclang | 2,408 of 3,044 files, the ones clang reads with the include paths given and no other build flags (ninja, greenlet, pybind11's headers and tests, matplotlib, RE2, llama.cpp, abseil, gRPC core): 42,070 functions with their class, kind, access, `static`, `const`, `virtual`, first line and parameters, 38,999 local variables, 6,459 types with 6,062 field lists, 397 constant lists, 2,704 typedefs and aliases, 2,919 variables, 2,818 namespaces, 2,775 macros and 22,327 includes. 3 methods in gRPC differ in their class: each is defined through a class derived from the one that declares its nested class, `CertificateProviderStore::PluginDefinition::JsonLoader` where clang finds `CertificateProviderStoreInterface::PluginDefinition`. No file is left unread. |

A difference on your code is worth a bug report with the few lines around it: the lexers are the
ground everything else for these languages stands on.

The Rust checks build a small helper that depends on `proc-macro2` and `syn`. On an air-gapped machine,
vendor those crates and name the directory in a cargo config beside the helper; the Go, C and C++ checks
need no download. The C and C++ declarations checks load libclang with `ctypes`, so they need the shared
library and no Python package; set `LIBCLANG` to its path if it is not found.

What the Rust reader leaves alone on purpose: inside a macro call it reads functions and nothing else,
because a macro's arguments are tokens, not items (`forward_to_deserialize_any! { struct enum }` declares
no type). `syn` does not look inside macro calls at all, so those functions are compared by neither side.
