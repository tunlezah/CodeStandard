# Changelog

## Unreleased

- Added the GitLab files `docs/offline-setup.md` and `CONTRIBUTING.md` describe: `.gitlab-ci.yml`, which runs the
  three checks from `AGENTS.md` on an image named by `STDX_CI_IMAGE` and downloads nothing, and an issue and a
  merge request template in `.gitlab/`. GitHub shows the same template for a pull request. A test checks that both
  CIs run the checks `AGENTS.md` names and that every file the documents name exists.
- The demo's example seed list, `examples/demo/avoid_seeds.csv`, has seeds for Go (TLS checks switched off,
  `unsafe`, a command run through a shell, `panic`), Rust (`unsafe` blocks, `mem::transmute`, `unwrap` outside
  tests) and C++ (unbounded string copies, `reinterpret_cast`, `system`), beside the Python and C ones. A test
  checks that every seed passes its self-test and finds its example in code, with comments and strings blanked.
- NAM-04, how constants are named, has a `kPascalCase` option: a `k` before a capitalised name with no
  underscore, `kMaxRows` or `kURL`, as Google's C++ style names constants. Scripts answer it in Python, Go, Rust,
  C and C++; such a name was reported as `other`, or in Python and Go as `same_as_variables`.
- The avoid stage writes `checkpoints/decisions.template.toml` beside `B_review.md`: every decision Checkpoint B
  asks for, commented out, with the options or resolutions it takes. Copy it to `decisions.toml` and uncomment
  what you decide. A choice is written as `CHOOSE`, so a line uncommented and not filled in is refused with the
  values it takes instead of deciding anything.
- A run no longer publishes example bans as the team's own. With `paths.avoid_seeds` empty it used the five
  packaged example seeds, and every one appeared in the standard as **Prohibited (declared)**. A run now reads a
  seed list only when its config names one. The example list moved beside the demo's config, to
  `examples/demo/avoid_seeds.csv`, and the demo names it, so the demo's standard is unchanged.
- `docs/offline-setup.md` shows how to run `stdx conform` on each merge request: what the CI image holds,
  the GitLab job, and what a failing job prints. A test runs the job's command as written and compares its
  output with the one the document shows.
- stdx numbers source lines as compilers, editors and Python's `ast` do: a line ends only at `\n`, `\r\n`
  or `\r`. It split lines with `str.splitlines()`, which also breaks at a form feed, a vertical tab,
  `\x1c` to `\x1e`, `\x85` and the Unicode line and paragraph separators, so in a file holding one of
  them the line a C, C++, Go or Rust answer cited, the lines a chunk showed the model and the masked lines
  the avoid search read all came after the place meant. A Python answer cited the right line from `ast`,
  but the text shown for it was taken from a later one. Form feeds between sections are common in C
  sources and in older Python.
- The C++ lexer reads two kinds of literal as clang does. A raw string whose tag holds a quote,
  `R"""( ... )"""`, was read as an empty string and then code, so a bracket in its text went unpaired
  and the reader left the file unread: matplotlib's `ft2font_wrapper.cpp` is one. A literal with a suffix, `"x"_a`, `"text"sv` or
  `'c'_ch`, now keeps its suffix, which was read as a word of code; a word that is not a suffix, as in
  `"%"PRIu64`, is still a token of its own, and C literals take no suffix. The reader of structure still
  sees a suffix as the word after its value, so a literal operator is named as clang names it,
  `operator""_km`, now also when a space stands before the suffix, `operator"" _km`, as in pybind11.
- A model answer whose anchor is only a keyword of Go, Rust or C++, such as `defer`, `range`, `mut`,
  `match`, `unsafe`, `constexpr`, `typename` or `noexcept`, is now refused as one that is only a Python or
  C keyword already was: the word is on too many lines to show which one the answer means. The parser takes
  its keywords from the C, C++, Go and Rust readers, so the two lists cannot drift apart.
- `stdx conform` no longer holds code the team did not write to its rules. The Python checks, like the
  measured ones, read only the files inventory would put in scope, so a virtual environment, vendored code,
  a path `exclude_globs` names and a generated file give no findings.
- `stdx conform` has a `measured` check for every language stdx reads. An owner who accepts a rule such as
  `c:NAM-01` or `cpp:CPP-03` can name the option it asks for, `"params": {"option": "snake_case"}`, and
  conform runs the measure stage's scripts over the target repo and reports, with its file and line, each
  script answer to that question that is not the option or one listed in `"accept"`. `stdx policy-check`
  refuses an option the question does not have, and a language in which no script answers the question.
  The check reads only the files inventory would put in scope, so vendored, generated and excluded files
  are not held to the rule. Advisory rules for languages other than Python are now reported when the target
  repo has files in them, and a rule's roles are read from a file's path inside the repo, not from the
  directories above it, so a repo kept under a `tests` directory is no longer all test code.
- Added a C++ question pack, CPP-01 to CPP-15, answered by script over every C++ file: the header guard,
  `using namespace` in headers or source files, whether an object made on the heap is owned by a smart pointer
  or by `new` and `delete`, `override` or `final` on a method that overrides a base class's, `explicit` on a
  converting constructor, `enum class`, an unnamed namespace or `static` for a function only its own file uses,
  `nullptr` or `NULL`, named or C casts, `using` or `typedef` aliases, the test framework, `const` on accessors,
  `<cstdio>` or `<stdio.h>`, the unbounded string functions, and `constexpr` or `#define` constants. Overrides
  and inheritance are judged against the classes of the whole repo, and a function's linkage against the
  declarations in the repo's other files. An implicit converting constructor marked `NOLINT` is an exception
  its author made, and is not counted. Test files answer only the questions about tests, headers, aliases and
  comments.
- For C++, scripts also answer thirteen questions from the core bank: STR-01, STR-02, ERR-02, NAM-07, DOC-02,
  DOC-07, DOC-09, SEC-06, ERR-08, TYP-02, TYP-06, TYP-10 and DEP-04. STR-01, STR-02 and ERR-02 are now
  `source=script` in the bank; other languages are still asked them. On the five C++ repos the plan asks the
  model 1,576 C++ questions instead of 2,121, in 535 calls instead of 554, and its input falls from 7,627,730
  to 7,324,871 tokens: SEC-06 was the only security question asked of test files, so those 19 calls go. The
  documentation calls ask about 105 questions instead of 90, one more for each pack question. Script answers
  for C++ rise from 5,231 to 17,008, and each of the 10,573 that cite a line, in 1,215 files, cites one that
  holds its anchor.
- The measure stage reads C++ with the reader, as it reads C (`lang_cpp.py`). Scripts now answer NAM-01 to
  NAM-04, NAM-08 and DOC-01 for C++: local variable names, the marks on private and protected data members
  (`count_`, `m_count`, `mCount`, or the access label alone) and doc comments are newly measured, and
  function, type and constant names come from the declarations rather than line patterns. Constructors,
  destructors, operators and methods that override a base class's are not judged for their names. A header's
  interface is its free functions and public methods outside an unnamed namespace or one whose name ends in
  `detail`, `internal` or `impl`, and a method defined in a source file is documented by the comment at its
  declaration in the repo's header. NAM-08 is now `source=script`; C++ settles TYP-01. Function lengths are
  measured for C++, the outline's symbols and includes come from the reader, a large C++ file is cut at its
  declarations as a C file is, and the architecture lens is shown an include graph between C++ modules, a
  source file with the header of the same name. On five C++ repos (ninja, pybind11, greenlet, re2, abseil)
  the plan asks the model 2,121 C++ questions instead of 2,223. It makes 554 calls instead of 547 and its input
  grows from 7,131,935 to 7,627,730 tokens. The C++ units grow from 839,041 to 910,357 tokens: cut at
  declarations, the chunks cover 3,163 more lines, and 1,362 lines of includes are shown again above later
  chunks. re2's units need one more call per lens. (Part of backlog items 3, 4 and 21.)
- The reader in `lang_cfamily.py` now reads C++ as well as C. A `<` after a name opens a template's arguments
  when its `>` comes before anything they cannot hold, so `std::map<int, std::vector<int>>` pairs and
  `a < b && c > d` compares. A class, struct or union is read member by member: data members with their access,
  static members apart, and methods with their kind (constructor, destructor, operator, conversion), `virtual`,
  `override`, `final`, `const`, `explicit`, `friend` and `= default`, `= delete` or `= 0`. A method defined
  outside its class takes the class from its qualifier, `Store<T>::Shelf::load`, and a word in a qualifier is a
  namespace when the file or a file it includes opens or uses one of that name. Named, nested, inline and
  unnamed namespaces are read, and `using` aliases and `using namespace`. A macro after a declarator annotates
  it (`int count_ ABSL_GUARDED_BY(mu_);`), a macro alone on its line stands alone, a macro call at the top of a
  file that nothing types (`CHECK(1);`, `BENCHMARK(BM_Load)->Arg(8);`) declares nothing, and
  `Store store(4, "a");` makes a variable rather than declaring a function. Locals are read in conditions,
  after labels and in the bodies of lambdas. `tools/validate/check_structure.py cpp` compares the reading with
  libclang: functions with their class, kind, access, `static`, `const`, `virtual`, first line and parameters,
  local variables, types with their fields and static members, enumerators, typedefs and aliases, variables,
  namespaces, macros and includes. On the 2,408 files of ninja, greenlet, pybind11, matplotlib, RE2, llama.cpp,
  abseil and gRPC core that clang reads with their include paths, all of it is read the same (42,070 functions,
  38,999 local variables, 6,459 types, 22,327 includes) except the class of 3 gRPC methods, each defined through
  a class derived from the one that declares its nested class. No file of the 3,044 is left unread. In C,
  `const struct KV kv;` inside a struct now declares the field `kv`. (Part of backlog items 3 and 4.)
- Added a reader for C, `lang_cfamily.py`, that finds a file's declarations from its tokens with no
  preprocessor: functions with their parameters, lines, storage and local variables, old-style definitions
  included; structs, unions and enums with their fields and constants; typedefs, file-level variables,
  macros with their kind, includes and the header guard. It leaves out the `#if` branches no build reads
  (`#if 0`, `__cplusplus` in C, a branch that ends in `#error`), reads one of the branches where they cannot
  stand together, takes a macro called above or inside a declaration for what it is, reads the name out of
  `FN(Name)` and `Py_UNUSED(name)`, and learns what a macro such as `LOCAL` or `FORCE_INLINE` means from the
  file and the files it includes. `tools/validate/check_structure.py c` compares it with libclang, which it
  calls through `ctypes`. On 660 files of hiredis, lz4, brotli, zstd, cffi, psutil, uwsgi, zlib, c-ares, upb
  and BoringSSL's headers that clang reads without the build's flags, every function, parameter list, local
  variable, type, field, constant, typedef, macro and include is read the same (13,239 functions, 17,332
  local variables); 243 of 5,221 static functions and the `extern` of 15 of 803 variables differ, each behind
  a macro that has two meanings. No file of the 1,116 is left unread. (Part of backlog items 3 and 4.)
- Added a C question pack, C-01 to C-24, answered by script over every C file: the header guard, `goto` and
  where it jumps, unbounded string functions, whether the result of `malloc`, `calloc`, `realloc` or `strdup`
  is checked before it is used, whether `realloc` writes over the pointer it was given, how array allocation
  sizes are computed, which types carry sized integers and which carry sizes and counts, `static` for
  functions only their own file uses, typedef names for structs, macros or `static inline`, `//` or `/* */`,
  `atoi` or `strtol`, formats that are not literals, `default` labels, braces, where the function brace and
  the pointer star stand, `sizeof` of the object or the type, casting `malloc`, where locals are declared,
  the test framework, `alloca` and variable-length arrays, and what a failing function returns. The reader
  now records for each local variable whether it was declared at the top of its block, after statements or in
  a `for` header.
- For C, scripts also answer eleven questions from the core bank: NAM-07, DOC-02, DOC-07, DOC-09, SEC-06,
  ERR-08, TYP-02, TYP-06, TYP-08, TYP-10 and DEP-04. DOC-02, TYP-06, TYP-08 and DEP-04 are now
  `source=script` in the bank; other languages are still asked them. On the six C repos the plan asks the model
  1,656 C questions instead of 2,162. It makes 670 calls instead of 664: documentation is asked about every
  pack question, and the C pack adds six calls for it. Every answer on the 523 `.c` and `.h` files of the six
  repos cites a line that holds its anchor. (Backlog item 7.)
- For C and C++, dependency pinning (DEP-05) is read from the build files by `cbuild.py`: the ones in the
  directories of the code and the directories above them. It reads CMake's `FetchContent`, `ExternalProject`,
  CPM, `find_package` and `pkg_check_modules`, with the variables a file sets one way only; Meson's
  `dependency()` calls and the wrap files of its subprojects; `conanfile.txt`, and `conanfile.py` as a syntax
  tree that is never run; `vcpkg.json` with its baseline and overrides; `MODULE.bazel` and `WORKSPACE`;
  `PKG_CHECK_MODULES` in `configure.ac`; and `.gitmodules`. A commit, a release tag or a download checked
  against a hash is exact; a minimum version is a range; a branch, or a library asked for by name with no
  version, is unpinned. A version the build works out, such as a variable set two ways or a cache variable
  left empty for the builder, is not counted, nor are CMake's find modules or parts of the toolchain such as
  threads and Python. Each build file is answered on its own, as a `Cargo.toml` is. On seven projects built
  with CMake or Meson (pygobject, matplotlib, pyzmq, onnx, ninja, pybind11, llama-cpp-python), 25 build files
  give 46 answers, 20 for C and 26 for C++: 20 exact, 10 range and 16 unpinned, each citing a line that holds
  its anchor. llama-cpp-python's build files lie in its vendored copy of llama.cpp, which the inventory leaves
  out. The six C repos above build with `setup.py` alone, so they give none, and their plan is unchanged.
- The outline shows the architecture lens an include graph for C, as it does an import graph for Python, Go
  and Rust. A node is a module: a `.c` file with the `.h` file of the same name, beside it or, when the name
  is unique, anywhere, and with the private headers beside it such as `store_internal.h`. An `#include` is
  followed to a C file of the repo the way the reader resolves it, and a cycle is a group of modules that each
  include the others' headers. On the six C repos it finds 2 cycles in brotli, 1 in hiredis and 1 in psutil,
  and none in lz4, uwsgi or python-zstandard. (Part of backlog item 21.)
- A large C file is cut at its declarations, as Go and Rust files are. A chunk starts with the comment above
  a declaration, the macro call that leads it and an `#if` that opens directly above it, and the file's
  includes are shown again above every later chunk. On the six C repos the 21 later chunks that began inside a
  function now all begin at a declaration; the plan keeps its 525 units, and its input grows from 8,642,034 to
  8,903,260 tokens with the repeated includes. A file whose brackets do not pair is still cut by line count.
- The measure stage reads C with this reader. Scripts now answer NAM-01 to NAM-04 and DOC-01 for C: local
  variables and doc comments are newly measured, and function, type and constant names come from the
  declarations rather than line patterns. Each file is read with the macros of the files it includes, and a
  function in a `.c` file is documented by a comment at its definition or at its declaration in a header. A
  capitals or PascalCase prefix (`ZSTD_`, `ZstdCompressor_`) is set aside before a function name is judged. C
  settles TYP-01, STR-01, STR-02, ERR-02 and TYP-07, which are no longer asked. Function lengths are now
  measured for C, and the outline's symbols and includes come from the reader. On six C repos (brotli,
  hiredis, lz4, psutil, uwsgi, python-zstandard) the plan asks the model 2,162 C questions instead of 2,484,
  in the same 664 calls.
- A `.h` file is C or C++ by what it holds, not always C. Anything a C compiler would refuse makes it C++: a
  class, a namespace, a template, an access label, `std::`, a C++ cast, or a standard header named without
  `.h`. What stands under `#ifdef __cplusplus` does not count, and an `extern "C"` wrapper there marks a header
  written for C, so the C interface of a C++ library stays C. A header that could still be either goes with its
  directory: C++ beside C++ sources and no `.c` file, or, in a directory of headers alone, beside a header that
  is C++. On the test corpus of 2,641 headers, 1,334 are C++ by their own code and 220 by their directory.
  (Part of backlog item 41.)
- Added a Rust question pack, RS-01 to RS-25, answered by script over every Rust file: `unwrap` and `expect`
  outside tests, the macros that panic, the error type fallible functions return (the crate's own, a
  library's, `anyhow` or `eyre`, a boxed `dyn Error`, the standard library's, or a string), whether error types
  derive or implement `Error`, the logging crate, unsafe code and foreign functions, `# Safety`, `# Errors` and
  example sections in the documentation of public functions, `Self` against the type's name, `Debug` on public
  types, `as` against `from` and `try_from`, how a literal becomes a `String`, the async runtime, grouped
  against separate `use` declarations, test names, tests that return a `Result`, and test libraries. Per crate
  or package it reads the `unsafe_code`, `missing_docs` and clippy lints from the root file's attributes or the
  manifest's `[lints]` table, `mod.rs` against a named file, whether `Cargo.lock` is kept (tracked by git, where
  the repo is a git checkout), the edition and `rust-version`.
- For Rust, scripts also answer ten questions from the core bank: boolean name prefixes (NAM-07), TODO markers
  (DOC-07), banner comments (DOC-09), whether an `unsafe` block is explained and marked `SAFETY` (DOC-10),
  whether `#[allow]`, `#[expect]` and `unsafe` carry a reason (SEC-06), assertions outside tests (ERR-08),
  mutable statics (TYP-02), async or threads (TYP-10), `crate::`, `super::` or glob imports (DEP-01) and
  parametrised tests (TST-06). DOC-10, ERR-08, TYP-02, TYP-10 and DEP-01 are now `source=script` in the bank;
  languages without a measurer for them are asked as before. On the test corpus of 13 repos the plan drops
  from 757 model calls to 723.
- The Rust reader records, for each function, the lines of its documentation comment; for each `unsafe`
  block, whether a `SAFETY` comment, another comment or nothing explains it; whether an `impl` is `unsafe`; and
  the line of each crate attribute.
- For Rust, dependency pinning (DEP-05) is read from `Cargo.toml`: every dependency table, including target
  and workspace tables. A bare `"1.2"` counts as a range, as cargo reads it; `=1.2.3`, or a git revision or
  tag, as exact; `*`, or a git branch, as unpinned. A crate given by path, or one that takes its version from
  the workspace, is not counted. The model used to be asked this of every Rust source file.
- Dependency pinning (DEP-05) is judged once per repo, like the other questions a manifest answers. It was
  judged per file, so a repo's one requirements file never reached the three files a repo needs to vote, and
  the question always ended as "not enough evidence". It is no longer put to the model with source files of a
  language that has no reader for manifests: a source file does not show how versions are pinned.
- The repo outline carries an import graph for Rust: which module files use which, with the cycles and the most
  used modules. A path is followed to the longest module that has a file of its own, from `use` declarations
  and from paths spelled out in the code; `super` and `self` are counted from the inline module they stand in;
  a file in `tests/`, `examples/`, `benches/` or `src/bin/` is a crate of its own; and the library crates of a
  workspace are found by the name in their `Cargo.toml`. (Backlog item 21.)
- A Rust file reports the modules it uses, not every item: `crate::read` for `crate::read::{Fused, IoRead}`.
- The tally counts every file a script answered about as asked. A script also answers a source question from
  the helpers of a test file, and a test question from the tests inside a Rust source file; those files were
  missing from "files asked", so more files could show evidence than were asked.
- A Rust file named `tests.rs` or ending in `_tests.rs` is a test file. Kept beside the module it tests, it
  was read as source code.
- A Rust test module written inside a source file (`#[cfg(test)] mod tests`) becomes units of its own with the
  role `test`. The questions about tests are asked of it, and the questions about source code are asked of the
  rest of the file without it; before, the test code was read as source code and the test questions were never
  asked. On the test corpus that is 32 test modules in the sample that no test question had reached.
- A large Rust file is cut into units at its items, each chunk starting at an item's documentation comment or
  first attribute, with the file's `use` declarations, external modules and crate attributes shown again above
  every later chunk. An `impl`, trait or module too large for one chunk is cut at the items inside it. On the
  test corpus 19 of 1,130 later chunks start inside a function, each in a function larger than a chunk; cut by
  line count it was 306 of 1,082.
- Rust is measured by script: function, variable, type and constant naming (NAM-01 to NAM-04), doc comment
  coverage of public functions and of the methods of public traits (DOC-01), function length, and an outline
  of modules, traits, types, trait implementations and functions for the architecture lens, with the modules
  each file uses. Test code is not judged, and neither are names a C interface decides (`extern` functions,
  `#[no_mangle]`, `#[repr(C)]`). Before, the model was asked all of these.
- A Rust file with a `#[cfg(test)]` module answers TST-01 with `in_source_file`. Tests written inside source
  files used to go unseen. (Part of backlog item 41.)
- Rust settles six questions itself, which are no longer asked: type annotations, marking immutability, marking
  private members, marking a module's interface, inheritance depth and releasing resources.
- Added `stdx.lang_rust`, which reads a Rust file's items: functions with their visibility, parameters,
  return type, the `impl`, `trait` or `mod` they sit in and their line span; structs, enums, unions and
  traits with fields, variants and derives; constants, statics, modules, impl blocks with their trait, every
  path a `use` brings in, macros, crate attributes, `#[test]` functions and `#[cfg(test)]` modules, and
  `unsafe` blocks with whether a `SAFETY:` comment stands above them. `tools/validate/check_structure.py rust`
  compares it with the `syn` parser; on 418 files of 13 crates every fact agrees, 9,530 functions among them.
- The Rust lexer reads a raw lifetime (`'r#async`) as a lifetime, not as the start of a character literal.
- Added a Go question pack, GO-01 to GO-17, answered by script over every Go file: how initialisms are written
  (`userID` or `userId`), receiver names, whether errors are wrapped with `%w`, formatted or returned as they
  are, `errors.Is` against direct comparison, panics outside tests, where a `context.Context` goes, named
  results, `init` functions, `any` against `interface{}`, the logging package, how goroutines are waited for,
  `unsafe` and cgo, the test package, the assertion library, test names, vendoring and `replace` directives.
- For Go, scripts also answer five questions from the core bank that the model used to read: boolean name
  prefixes (NAM-07), table-driven tests (TST-06), TODO markers with an owner or ticket (DOC-07), banner
  comments (DOC-09) and lint suppressions with a reason (SEC-06). Their `source` in the bank is now `script`;
  languages without a measurer for them are asked as before.
- `applies_to` may be `repo`: a question with one script-read answer for each repo or module.
- A script's "not there" now votes. A script reads whole files, so the absence it reports is a fact; a
  model's "not there" still never votes. Python code with no type annotations is reported as having none
  (it was "not enough evidence"), and doc comment coverage no longer leaves out the files that have none,
  which had inflated every repo's share.
- `min_evidence_share` applies to model-read questions only. A script answer found in few files means few
  files have the thing, not that the evidence is thin.
- The repo outline carries an import graph for Go: which of the repo's own packages import which, resolved
  through the module path in `go.mod`, with the most imported packages. `metrics/<repo>.json` holds one graph
  per language under `import_graphs`; `import_graph` is still the Python one.
- A large Go file is cut into units at its top-level declarations, each chunk starting at a declaration's
  comment, with the package clause and imports shown again above every later chunk. It used to be cut by
  line count, so a chunk could start in the middle of a function with no imports in sight.
- Go is measured by script: function, variable, type and constant naming (NAM-01 to NAM-04), doc comment
  coverage of exported functions (DOC-01), function length, and a full outline of types and functions for the
  architecture lens. Before, the model was asked all of these and the outline missed every method.
- A language reader can declare questions the language itself settles. They are not asked, get no answer, and
  are listed in Appendix A with the reason. For Go: type annotations, test location, version pinning,
  private-member marking, inheritance depth and assertions. Go file names are judged without the endings
  the go tool reads (`_test`, `_linux_amd64`), and names by their word breaks, not their first letter.
- Added `stdx.lang_go`, which reads a Go file's declarations: package, imports, functions and methods with
  receivers, parameters, results and line spans, types with fields and methods, constants, variables and
  documentation comments. `tools/validate/check_structure.py go` compares it with `go/parser`; on 1,658 files
  of the Go source tree it agrees on all 16,552 functions and every other declaration in valid programs.
- The avoid search reads code only in C, C++, Go and Rust, as it already did in Python: a pattern no longer
  matches inside a comment or a string. Answers about these languages record `anchor_in` too. (Backlog item 4.)
- Added `stdx.lexing`: lexers for C, C++, Go and Rust that find every comment and literal and return the code
  with them blanked, column for column. They handle C++ raw strings and digit separators, Go raw strings, and
  Rust nested comments, raw strings and lifetimes. `tools/validate/check_tokens.py` compares them with the
  Go scanner, clang and the Rust tokenizer; on the test corpus all 911 files and 462,002 tokens agree.
- `anchor_in` is `comment_or_string` only when the anchor lies wholly inside a comment or a string. An anchor
  that covered code and a string literal, such as `os.environ["KEY"]`, was marked as not being code.
- The C measurer no longer reads a call after `return` or `else` as a function definition. The names of
  functions a file calls were counted as that file's own naming style.
- The HTTP client refuses redirects. A 302 from the endpoint used to be followed: the API key went to the other
  host and its reply was stored as a model answer. A plain-http endpoint that is not this machine gets a warning.
- Only regular files inside a repo are read. A symbolic link is never followed or read: not a linked file, not a
  linked directory, not a link in the middle of a path. A requirements file linked to a file outside the repo
  used to be read and quoted. Each inventory counts the links in `skipped_links` and Checkpoint A lists them.
  `stdx conform` follows the same rule.
- Evidence lines are masked where they are stored, so a credential in an example line no longer reaches
  `tallies.json` or the draft prompt unmasked.
- Git is run so that a repo's own `.git/config` cannot start a program: the file system monitor, hooks and
  signature checks are switched off for every command, with a timeout. A dirty tree is found by hashing files
  against `git ls-tree`, not with `git status`, which runs the repo's content filters. A git failure stops the
  run with git's message instead of a traceback. Inventorying a planted repo used to run its programs.
- `--dry-run` makes no model call in any stage. `run-all --dry-run --from-stage observe-r1` used to report the
  pending observe calls and then send the cluster, avoid and draft calls and write a standard. A dry run now
  stops at the first stage that would call the model.
- `checkpoints/decisions.toml` is checked when it is read: unknown sections and keys, a rule key that names no
  question of the run, a winner that is not an option of its question, and an unknown resolution all stop the
  stage with the file name and the key. A winner that was not an option used to become a rule.
- A question settled at Checkpoint B is restated for the chosen option: repos and files following it, deviations
  and example. It used to show "0 of 3 repos" or keep the old winner's counts. `render` rewrites
  `deviations.csv` with the decisions applied.
- The config is checked when it is loaded. An unknown key is refused with the likely name (`call.code_token`:
  did you mean `call.code_tokens`?), as are a value of the wrong kind, counts below their minimum, a majority
  threshold above the consensus threshold, `max_unit_tokens` above `code_tokens`, and a file under `[paths]`
  that does not exist. Typos used to be merged in and ignored. `[paths]` entries are relative to the config file.
- Call ids and cache keys now cover each question's wording and options and the model settings (mode, name,
  temperature, `max_output_tokens`, `extra_body`). Rewording a question or switching models used to reuse the
  old answers without a word. Every existing call id changes, so a workdir from an earlier version is re-asked.
- Working files are written to a temporary name and moved into place, so a stopped run leaves no half-written
  file. The draft retry is asked afresh; it used to be served the answer that had just been refused.
- `stdx reask CALL_ID` forgets one stored answer so that `resume` asks it again.
- `model.context_tokens` sets the model's window and `call.reasoning_tokens` an allowance for thinking. With a
  window set, `plan` builds and measures every observe prompt and stops with advice when one cannot fit together
  with its answer; the same check runs before each cluster, avoid and draft call, and cluster batches and the
  outline are sized from the same budget. Checkpoint A prints the largest call. Default 0: nothing is checked.
- An observe answer cut off at `max_output_tokens` keeps its complete lines and the unanswered questions are
  retried with half the units. It used to fail the call on every resume. The default `max_output_tokens` is
  3000 (was 2000), enough for a full batch of answer lines and notes.
- Thinking text is removed before any model answer is parsed: `<think>` and `<thinking>` blocks, text before a
  closing tag whose opening tag is missing, and text after an opening tag that is never closed. Answer-shaped
  lines a reasoning model drafted while thinking were accepted as findings in every stage.
- `[model.extra_body]` is merged into every request, so an operator can send the server's switch for thinking
  mode. `docs/offline-setup.md` lists the server settings to check: context length, thinking mode, chat template.
- An anchor must be able to identify its line: three or more characters, a letter or digit among them, and not
  a bare keyword. `A|U1|NAM-06|full_words|41|e` was accepted for `def ld_cfg(p):`. The observe prompt says so, and
  its example uses question ids that are not in the bank, so a copied example line is refused. Prompt change:
  expect new reject reasons `anchor too short` and `anchor is only a keyword`; every call id changes.
- Python answers record `anchor_in` (`code` or `comment_or_string`), and each tally entry counts the answers that
  rest only on a comment or a string in `comment_anchored_answers`.
- The avoid stage no longer asks the model to propose constructs for a language with no settled practice and
  no declared rule. The prompt says to judge only from those lists, so with both empty any answer was a guess.
- Questions promoted from notes count the files they were asked about. The count looked at round 1 only, so it
  was always 0 ("3 of 0 asked files") and `min_evidence_share` never applied to them: a practice seen in a
  handful of files could be stated as a rule. A promoted practice now needs the same share of evidence as
  any other question.
- Architecture questions can reach a standing again. Each repo has one outline, but a repo needed three files
  before its vote counted, so every `ARC` question was `insufficient` whatever the answers were.
- Standings are counted over the production repos that contain the language (at least `min_files_per_repo`
  in-scope files), not over every production repo in the run. A C-only repo used to cap every Python rule at
  `majority`, and a language found in one repo was always `insufficient`; such a language now yields rules
  flagged as observed in only one repository. `production_repos` in a tally entry holds the per-language count.
- A run no longer stops for good at the first unanswered question. `thresholds.stage_stop_unanswered_share`
  (default 0.05) sets the share of asked question/unit pairs that may lack a usable answer, failed calls
  included. Above it the stage exits 12; below it the run goes on and reports the count. Set it to 0 for the
  old behaviour.
- Credential masking in prompts and snippets covers literal values only: a quoted value or a token-like word
  given to a name such as `password` or `token`. It used to mask whatever followed such a name, so
  `secret = os.environ["KEY"]` and `token: str` reached the model as `[REDACTED]` and the evidence was lost.
- The mock model builds its observe answers from the prompt text alone. It used to be handed the parsed lines and
  questions, so a prompt the validator disagreed with still passed every test.
- Prompts show source lines as written. They were HTML-escaped (`out-&gt;len`, `&quot;text&quot;`) while answers were
  checked against the unescaped line, so a correct answer with an anchor copied from the prompt was refused. Answers
  are now checked against exactly the text shown. Only credentials are masked and a literal data tag is made inert.
  Expect fewer `anchor not on line` rejects on code with operators and strings; rerun the pilot calls to compare.
- Restored `lang_c.py` and the current `inventory.py` and `parse.py`, which the last upload left out, and stopped
  tracking compiled files. Added the reviewed-answer fixture `tests/data/reviewed_answers.jsonl` and tests for the
  C measurer, owner policy, conformance, `stdx evaluate` and `stdx seed-compare`.
- Pilot audits now sample ordinary, `NA`, not-present, and unanswered model responses with question and
  unit identifiers. Human verdicts are summarized by language and question in the run report.
- Repository prompt data is escaped and common credential values are redacted; HTTP proxy use now requires
  an explicit config value. YAML config loading is removed to preserve the standard-library-only contract.
- Git LFS pointer files are excluded from source evidence, and a configured commit pin on a non-Git path
  now fails with a corrective message.
- Findings now show their repository, language, code roles and configured areas. Missing repository votes,
  low answer coverage and low per-repository evidence cannot produce consensus.
- Added a versioned owner-review policy format and explicit advisory versus blocking conformance output.
- Added offline reviewed answer fixtures and `stdx evaluate` scores by language and question, including rejects,
  missing answers, NA, and not-present answers. Fixture scores are not pilot results.
- Run reports now show asked files, positive evidence, NA, not-present, rejected and missing responses by
  language and question; parser refusals carry their resolved question context.
- Added an explicit owner-input register for review, release, operations, security, accessibility and other
  areas that source inspection cannot establish; the generated standard points to it.
- Added `stdx seed-compare` for independently completed workdirs, reporting sampled-file overlap and changes
  in shared question standings and winners.
- Real-model validation remains incomplete; demo output is not pilot evidence.

## 0.1.0

First version.

- Full pipeline: inventory, measure, plan, observe (two rounds), cluster, promote, tally, avoid, draft, render.
- Model access over any OpenAI-compatible endpoint, through prompt files for an agent CLI, or a mock for tests.
- Python measured by script with `ast`; other languages through model-answered questions.
- Three checkpoints with generated review sheets and a decisions file.
- JSON Schemas and `stdx check` for every working file.
- 53 tests. No third-party dependencies.

Not yet validated against a real model. See `docs/pilot.md`.
