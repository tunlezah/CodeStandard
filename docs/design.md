# Design

`stdx` turns several repositories into one evidence-backed `CODING_STANDARD.md`. Scripts do the
measuring and counting. A small model only answers closed questions about a few files at a time.

This file is the design of record for the project. Where it differs from earlier design notes, this
file and the code are right.

## Pipeline

| # | Stage | Run by | What it does | Writes |
| --- | --- | --- | --- | --- |
| 0 | configure | Person | Records the decisions in `docs/decisions.md`. | `stdx.toml` |
| 1 | `inventory` | Script | Lists each repo's files at its pinned commit. Classifies language and role. Marks vendored, generated, minified, binary, large and stale files as excluded. Finds linter, formatter and CI files. | `inventory/` |
| 2 | `measure` | Script | Counts what needs no judgement: indentation, line length, function length, naming case, doc and type coverage, test layout, version pinning. Builds one outline per repo, with the Python import graph and its cycles. | `metrics/`, `plan/outline/` |
| 3 | `plan` | Script | Draws a seeded, stratified sample. Cuts large files at top-level definitions. Packs units into batches and writes one call per batch and lens. | `plan/`, `checkpoints/A_review.md` |
| A | checkpoint | Person | Checks scope, sample and cost. | `checkpoints/A.approved` |
| 4 | `observe-r1` | Model | Answers one lens's questions per unit and adds notes. | `obs/raw/` |
| 5 | (validate) | Script | Parses lines, checks options and anchors, checks completeness, retries incomplete calls once with half the units. Runs inside observe; `validate` reruns it alone. | `obs/` |
| 6 | `cluster` | Model | Groups each lens's notes into named practices. | `clusters/` |
| 7 | `promote` | Script | Turns groups seen widely enough into yes/no questions and plans round 2. | `questions_promoted.csv` |
| 8 | `observe-r2` | Model | Same prompt as stage 4, promoted questions only, over half the sample. | `obs/` |
| 9 | `tally` | Script | Counts options per question per repo. Assigns a standing. Lists deviations and declared rules the code breaks. | `tallies/`, `out/deviations.csv` |
| 10 | `avoid` | Model, then script | Collects avoid candidates, self-tests each search pattern, searches every in-scope file. | `avoid/`, `checkpoints/B_review.md` |
| B | checkpoint | Person | Settles splits, confirms absences, drops unwanted rules. | `checkpoints/decisions.toml`, `B.approved` |
| 11 | `draft` | Model | Writes a title, one rule sentence and a short detail per rule. | `draft/rules.jsonl` |
| 12 | `render` | Script | Builds the standard, the run report and the manifest from data. | `out/` |
| C | checkpoint | Person | Reads the draft, adds rationale, signs off. | `checkpoints/C.approved` |

The model is called in five stages. Each is followed by a script check.

Observed standings remain candidates. `stdx policy-init` creates owner-review records with evidence
provenance, and a person must record an explicit decision, rationale, strength, applicability and
exceptions before the rule appears in approved policy output. `stdx conform` runs only checks named by
accepted policy records; advisory entries never block.

## Rules the design follows

1. **The script decides, the model answers.** The model never plans, picks files or chooses a next step.
2. **One narrow job per call.** One lens, at most 12 questions, at most 6 files.
3. **Closed questions first.** Answers come from a fixed option list so a script can tally them.
4. **Scripts count; models never do.** Every number in the standard comes from `tally.py` or `measure.py`.
5. **No line, no answer.** Each answer cites a line and an anchor copied from it. `parse.py` checks the anchor is there.
6. **NA is a good answer.** It is the main guard against guessing.
7. **Stay far below the window.** The default is 30k tokens of code per call. With `model.context_tokens` set, `plan` measures every assembled prompt and refuses a call that cannot fit with its answer; cluster batches and the outline are sized from the same budget.
8. **One finding per line.** A malformed line costs one finding, not the whole call.
9. **Stable prefix, question last.** System prompt and code come first, so a prefix cache can reuse them across lenses.
10. **Observe, then judge.** Reading calls describe. Nothing is ranked until the tallies exist.
11. **The model writes words; the script writes facts.** The model supplies only titles and rule sentences.
12. **Everything is resumable.** Raw model output is kept. Call ids are hashes of their inputs. Later stages are pure functions of earlier files.

## Standing

Assigned per question and language in `tally.py`. One repo, one vote.

- A repo **follows** an option when at least 70% of its files with evidence use it. A file showing two options gives each half a vote.
- **Consensus**: at least 80% of repos follow the same option. Repos are counted per language: only production
  repos with at least `min_files_per_repo` in-scope files in the language. A repo with no code in a language does
  not lower that language's standings, and a language found in a single repo still yields rules, each flagged as
  observed in only one repository.
- **Majority**: more than half do. The rest are repo-level deviations.
- **Split**: otherwise. It is an open decision, not a rule, until Checkpoint B settles it.
- **Insufficient**: fewer than 10 files gave evidence, or a model-read question drew evidence from under
  20% of the files it was asked about. That share guards against a model that answers only where it
  guesses. A script answers wherever the thing is, so its answers are not held to it.
- A model's "not there" never votes: it may not have been shown the place. A script reads the whole
  file, so its "not there" is a fact about that file and votes like any other answer. Code with no type
  annotations at all is reported as having none, not as lacking evidence.
- **Decided**: a split settled by a person in `checkpoints/decisions.toml`.

Each rule also carries warnings when they apply: seen in only one repository; missing evidence from
some production repositories; unstable under resampling (the result holds in under 90 of 100 bootstrap
resamples of files that already supplied evidence); and sensitive to weighting (pooling all files gives
a different answer from one vote per repo). These describe evidence coverage, not correctness.

To examine sampling variation, run independent workdirs with different configured seeds, finish each run,
then use `stdx seed-compare --workdirs seed-1 seed-2 ...`. It reports sampled-file overlap and whether each
shared question's standing and winner changed. This comparison does not measure model accuracy or validate
the policy itself.

All thresholds are configuration and are printed at the top of the standard. They are starting points,
not statistics.

Research-tier repos never vote. Their answers are reported next to the team rule where they differ,
and avoid-pattern hits in them are counted separately.

## What the script measures today

| Question | Languages | How |
| --- | --- | --- |
| NAM-05 file-name case, TST-01 test location | all | from paths |
| NAM-01 to NAM-04 naming case | Python | `ast` |
| NAM-01 to NAM-04 naming, DOC-01 doc comment coverage | C | `lang_c.py`: declarations read by `lang_cfamily.py`, checked against libclang. A prefix in capitals or a type's PascalCase name (`ZSTD_compressBound`, `Reader_init`) is set aside before a function name is judged. |
| NAM-01 to NAM-04 and NAM-08 naming, DOC-01 doc comment coverage | C++ | `lang_cpp.py`: declarations read by `lang_cfamily.py`, checked against libclang. A constructor, destructor, operator or a method that overrides a base class's (`override`, `final`) names nothing of its author's and is not judged. NAM-08 judges the data members that are private or protected: `count_`, `m_count` and `mCount` carry a mark, and a member with none is marked by its access label alone. |
| NAM-01 to NAM-04 naming, DOC-01 doc comment coverage | Go | `lang_go.py`: declarations read from the tokens of `lexing.py`, checked against `go/parser` |
| NAM-01 to NAM-04 naming, DOC-01 doc comment coverage, TST-01 tests inside a source file | Rust | `lang_rust.py`: items read from the tokens of `lexing.py`, checked against `syn`. Test code, and names that a C interface decides, are not judged. |
| DOC-01 doc comment coverage, TYP-01 annotation coverage | Python | `ast` |
| DEP-05 version pinning | Python | `requirements*.txt` at the repo root; one answer for each repo |
| DEP-05 version pinning | Rust | `cargo.py`: every dependency table of every `Cargo.toml`, read with `tomllib`. A bare `"1.2"` is a range, as cargo reads it; only `=1.2.3` or a git revision or tag is exact. Crates given by path or inherited from the workspace are not counted. |
| DEP-05 version pinning | C, C++ | `cbuild.py`: the build files in the code's directories and the directories above them. CMake's `FetchContent`, `ExternalProject`, CPM, `find_package` and `pkg_check_modules`, with the variables set one way only; Meson's `dependency()` calls and the wrap files of its subprojects; `conanfile.txt`, and `conanfile.py` read as a syntax tree, never run; `vcpkg.json` with its baseline and overrides; `MODULE.bazel` and `WORKSPACE`; `PKG_CHECK_MODULES` in `configure.ac`; `.gitmodules`. A commit, a release tag or a download checked against a hash is exact; a minimum is a range; a branch, or a library asked for by name with no version, is unpinned. A version the build works out, CMake's find modules and the toolchain (threads, Python) are not counted. |
| Indent, line length, comment share, file length | all | line scan |
| Function length, import graph and cycles | Python | `ast` |
| Function length | Go, Rust, C, C++ | `lang_go.py`, `lang_rust.py`, `lang_c.py`, `lang_cpp.py` |
| GO-01 to GO-17: initialisms, receiver names, error wrapping and comparison, panics, context placement, named results, init, `any`, logging package, goroutine waiting, unsafe and cgo, test package, assertion library, test names, vendoring, replace directives | Go | `pack_go.py`, from the declarations, the blanked code, the imports and `go.mod` |
| NAM-07 boolean prefixes, TST-06 table-driven tests | Go | `pack_go.py`: parameter, result and field types; subtests run in a range loop |
| DOC-07 TODO markers, DOC-09 banner comments, SEC-06 suppressions with a reason | Go | `lang_common.py`, from the comments the lexer finds |
| RS-01 to RS-25: `unwrap` and `expect`, panicking macros, the error type of fallible functions, how error types are implemented, logging crate, unsafe code and foreign functions, the `unsafe_code`, `missing_docs` and clippy lints, Safety, Errors and example sections in documentation, `mod.rs` or a named file, `Self` or the type's name, `Debug` on public types, numeric conversions, making a `String`, async runtime, grouped `use` declarations, `Cargo.lock`, edition, minimum Rust version, test names, tests that return a `Result`, test libraries | Rust | `pack_rust.py`, from the items and tokens `lang_rust.py` reads, the blanked code, the crate's root file and `Cargo.toml`. Code inside `#[cfg(test)]` and under `tests/` answers only the questions about tests. |
| NAM-07 boolean prefixes, DOC-10 explained `unsafe` blocks, SEC-06 `#[allow]`, `#[expect]` and `unsafe` with a reason, ERR-08 assertions outside tests, TYP-02 mutable statics, TYP-10 async or threads, DEP-01 `crate::`, `super::` or glob imports, TST-06 parametrised tests | Rust | `pack_rust.py`: the types of parameters, fields and `let` bindings; the comment at an `unsafe` block or an attribute; `static mut` and statics that hold a `Mutex`, an atomic or a `RefCell`; `rstest` and `test_case` attributes, or a loop with an assertion in a test |
| DOC-07 TODO markers, DOC-09 banner comments | Rust | `lang_common.py`, from the comments the lexer finds |
| C-01 to C-24: header guards, `goto`, unbounded string functions, whether an allocation is checked, where `realloc`'s result goes, array allocation sizes, sized integer types, the type of sizes and counts, `static` for file-local functions, typedef names for structs, macros or `static inline`, comment form, number parsing, literal formats, `default` labels, braces, the function brace, the pointer star, `sizeof` in allocations, casting `malloc`, where locals are declared, test framework, `alloca` and variable-length arrays, failure returns | C | `pack_c.py`, from the declarations `lang_cfamily.py` reads and the code with comments, literals and preprocessor lines blanked. `static` is judged against the repo's headers and the prototypes in its other files. Test files answer only the questions about tests, comments and layout. |
| NAM-07 boolean prefixes, DOC-02 doc comment format, DOC-07 TODO markers, DOC-09 banner comments, SEC-06 suppressions and warning pragmas with a reason, ERR-08 assertions outside tests, TYP-02 mutable file-level variables, TYP-06 enums or runs of `#define` constants, TYP-08 `snprintf` or `strcat`, TYP-10 threads or processes, DEP-04 `system` and `popen` or `exec` | C | `pack_c.py`: `bool` parameters and fields; `/**`, `///` and `@param`; `NOLINT`, `cppcheck-suppress`, `coverity[...]` and `#pragma ... diagnostic ignored`; an `exec` of a shell with `-c` runs a string. DOC-02, TYP-06, TYP-08 and DEP-04 are now `source=script` in the bank. |
| CPP-01 to CPP-15: header guards, `using namespace` in headers or source files, smart pointers or `new` and `delete`, `override` and `final`, `explicit` on converting constructors, `enum class`, an unnamed namespace or `static` for file-local functions, `nullptr` or `NULL`, named or C casts, `using` or `typedef` aliases, test framework, `const` on accessors, `<cstdio>` or `<stdio.h>`, unbounded string functions, `constexpr` or `#define` constants | C++ | `pack_cpp.py`, from the declarations `lang_cfamily.py` reads and its tokens, in which comments, literals and preprocessor lines play no part. Overrides and inheritance are judged against the classes of the whole repo, and a function's linkage against the declarations in the repo's other files. Test files answer only the questions about tests, headers, aliases and comments. |
| STR-01 classes or free functions, STR-02 inheritance depth, ERR-02 catch breadth, NAM-07 boolean prefixes, DOC-02 doc comment format, DOC-07 TODO markers, DOC-09 banner comments, SEC-06 suppressions with a reason, ERR-08 assertions outside tests, TYP-02 mutable file-level variables, TYP-06 enums or runs of `#define` constants, TYP-10 threads, processes or coroutines, DEP-04 `system` and `popen` or `exec` | C++ | `pack_cpp.py`: functions with a body by whether a class owns them; classes with methods or a base, followed through the repo's classes; `catch (...)` and `std::exception` catch all; `bool` parameters and data members, judged without the member's mark; the comment and command rules of `pack_c.py`. STR-01, STR-02 and ERR-02 are now `source=script` in the bank; languages without a measurer for them are asked as before. |
| Import graph between packages | Go | Import paths resolved through the module path in `go.mod`; no edge is guessed without one |
| Import graph between module files | Rust | `use` paths and paths spelled out in the code (`crate::`, `super::`, `self::`), followed to the longest module that has a file; the library crates of a workspace are named from their `Cargo.toml`. A `#[path]` attribute is not followed. |
| Include graph between modules | C, C++ | `lang_c.py`, `lang_cpp.py`: an `#include` followed to a file of the repo in the same language as the reader resolves it. A module is a `.c` file with the `.h` file of the same name (in its directory, or anywhere when the name is unique) and the private headers beside it (`store_internal.h`); any other file is a module alone. A C++ module is a source file (`.cc`, `.cpp`, `.cxx`) with the header of the same name (`.h`, `.hh`, `.hpp`, `.hxx`): `src/store.{cc,h}`. |
| Large files cut at declarations, header repeated | Python, Go, Rust, C, C++ | `ast`; `lang_go.py`; `lang_rust.py`, which also cuts an `impl`, trait or module too large for one chunk at the items inside it; `lang_c.py`, whose header runs to the last `#include` above the first function and whose chunks start with the comment and an opening `#if` above a declaration; `lang_cpp.py`, which cuts as `lang_c.py` does, and for which a namespace is not a declaration of its own: the declarations in it are. Other languages are cut by line count. |

A question marked `source=script` in the bank goes to the model for any language without a measurer.

A file's language comes from its ending, except for `.h`, which C and C++ share. The inventory reads the
header: code a C compiler would refuse (a class, a namespace, a template, `std::`) makes it C++, and what
stands under `#ifdef __cplusplus` is not counted. An `extern "C"` wrapper there marks a header written for
C. A header that could still be either goes with its directory.

C is read by `lang_cfamily.py`, from the tokens of `lexing.py` and without a preprocessor: the file is
read as its authors wrote it, not as one build sees it. It finds every function with its parameters,
first and last line, storage and local variables; structs, unions and enums with their fields and
constants; typedefs, file-level variables, macros, includes and the header guard. Three things stand in
for the preprocessor:

- **`#if` branches.** A branch that no build reads is left out: `#if 0`, `__cplusplus` in a C file, and
  a branch that stops with `#error`. Of the rest, all are read, because two definitions for two platforms
  are both code the team wrote. Where the branches cannot stand together, a function header written once
  for each platform above one body, or a brace opened in one branch and closed elsewhere, the first
  branch that fits the earlier choices is read.
- **Macros in a declaration.** A macro that is called alone on the line above a declaration
  (`DEPRECATED("...")`) leads it and is not part of it. One that is called among the words of a
  declaration (`MODEL("small")`) is an attribute. A macro in capitals that is handed one name builds a
  name from it: `FN(Count)`, `PRIVATE(ptr)` and `Py_UNUSED(self)` declare `Count`, `ptr` and `self`.
  `TEST(a, b) { ... }` is recorded as a function that a macro writes, and its name is not judged.
- **What a macro means.** `#define LOCAL static` makes `LOCAL int f(void)` static. The meaning is taken
  from the file's own definitions, else from the files it includes, directly or through another: a quoted
  include is looked for beside the file, then from the repo's root, then by the end of its path. A
  macro that is `static` under one `#if` and not under another has no meaning the script can know.

What this does not know: a function or type that a macro call writes whole (`DEFINE_STACK_OF(X)`), the
macros of headers outside the repo, and which of two definitions of a macro the build takes. A file in
which a bracket has no partner after all this is counted as unparsed. `tools/validate/check_structure.py c`
compares the reading with libclang's.

C++ is read by the same reader, with what C++ adds:

- **Template brackets.** A `<` after a name opens a template's arguments when its `>` comes before
  anything the arguments cannot hold: a `;`, a brace, a bracket that closes outside them, or a `&&` or
  `||` between two comparisons. `std::map<int, std::vector<int>>` pairs; `a < b && c > d` compares. The
  pair is then read as one bracket, so a comma inside it divides no parameters.
- **Classes.** The body of a class, struct or union is read member by member. Data members are its
  fields, with the access each one has; static members are listed apart. A method has its kind
  (constructor, destructor, operator, conversion), `virtual`, `override`, `final`, `const`, `explicit`,
  `friend` and a `= default`, `= delete` or `= 0`. A method defined outside its class takes its class
  from its qualifier, `Store<T>::Shelf::load`, with the namespaces left out. A word in a qualifier is a
  namespace when the file or a file it includes opens or uses a namespace of that name, and a class
  otherwise. A friend is not a member and has no access.
- **Namespaces.** Named, nested (`namespace a::b`), inline and unnamed ones; what stands in an unnamed
  one is internal to its file. `using namespace` is recorded with where it stands, and `using Name =
  type;` is a typedef.
- **Macros.** A macro after a declarator annotates it: `int count_ ABSL_GUARDED_BY(mu_);` declares
  `count_`, and `void load() const LOCKS_EXCLUDED(mu_);` declares `load`. A lower-case macro handed one
  word before a declarator, `const ElfW(Sym) *symbol`, gives a type. A macro alone on its line in a class
  (`Q_OBJECT`), or above a blank line (`ABSL_NAMESPACE_BEGIN`), stands alone. Below such a macro the
  access of a class's members is `unknown`, because the macro may write a label of its own.
- **Making a value is not declaring a function.** `Store store(4, "a");` and `Hook hook(on_load);`, where
  `on_load` is a function or variable of the file, make variables. So does a qualified name declared
  outside its class without a body, `std::atomic<int> Store::count_(0);`: C++ allows no other meaning.
- **Bodies.** Locals are read in conditions (`if (auto *found = find(key))`), after labels and `case`
  labels, and in the bodies of lambdas written in a declaration. A class defined in a body is not part
  of it: its members are not the body's locals.

What this does not know: the types of expressions, so `f(a)` at the top of a class is a method
declaration when `a` may be a type; a word in a qualifier that no file in reach names as a namespace;
the members that a macro writes; and which class declares a nested class named through a class
derived from it: `Derived::Options::load` is owned by `Derived::Options` as written, where the compiler
finds `Base::Options`. `tools/validate/check_structure.py cpp` compares the reading with libclang's.

The C measurer, `lang_c.py`, answers from this reading. It reads each file with the macros of the
files it includes, so `LOCAL int f(void)` is static when a header in the repo defines `LOCAL`. A
function in a `.c` file counts as documented when it has a comment at its definition or at its
declaration in one of the repo's headers; a header counts the functions it declares without
`static`. A constant is a `#define` with a value, an enumerator or a `const` variable; a macro whose
body is a type (`#define API void`) or a call without arguments is not one. Names of functions that
a macro writes (`TEST(a, b) { ... }`) and `main` are not judged.

The C++ measurer, `lang_cpp.py`, answers from the same reading. A header's interface is the functions
and public methods it declares outside an unnamed namespace and outside a namespace whose name ends in
`detail`, `internal` or `impl`; a source file's is the free functions it defines outside one, and the
methods it defines that a header of the repo declares, which are documented by the comment at their
declaration in that header. Constructors, destructors, operators and methods that override a base
class's are named by the language or the base, and are neither judged for their names nor counted
for documentation. A constant is a `#define` with a value, an enumerator, or a `const` or `constexpr`
variable or static member.

The Rust pack counts only what the code chose. A method of a trait implementation is left out of the
error-type question, because `FromStr` or `Read` wrote its signature; so is an error type that is a type
parameter or an associated type. `x.expect("(")?` is a parser's own method, not `Option::expect`. A
`OnceLock` or `Lazy` static is filled in once and is not mutable state. A `use` under `#[cfg]` could not
have been merged with its neighbours, and a path into another crate is neither absolute nor relative.
The crate-level questions are answered once for each crate or package: lints from the `#![...]`
attributes of `lib.rs` (or `main.rs` when there is no library) and from the `[lints]` table of its
manifest, a workspace's table included; the lock file where cargo writes it, which in a git checkout
counts only when git tracks it. Crates under `tests/`, `examples/`, `benches/` and `fuzz/` are left out.

Rust keeps unit tests inside the source file, in a `#[cfg(test)]` module. The plan cuts such a module
out as units of its own with the role `test`: the questions about tests are asked of it, and the
questions about source code are asked of the rest of the file without it. A file gives up to
`max_chunks_per_file` units of each kind.

Some questions have no answer in some languages, because the language leaves no choice: Go code cannot
omit its types, keep its tests in another tree or mark a name private with an underscore. Each language
reader lists these as `DECIDED`, with the reason. Such a question is not asked of the model, gets no
script answer, and is listed in Appendix A of the standard. For Go, names are judged by their word
breaks, not their first letter, which only says whether the name is exported; and file-name endings
the go tool reads, such as `_test` and `_linux_amd64`, are set aside before a file name is judged.
Rust settles six: types are always declared, a binding is immutable unless marked `mut`, an item is
private unless marked `pub`, a module exports only what it marks, there is no inheritance, and a value
is released when its owner goes out of scope. A Rust file whose brackets do not pair is not valid Rust;
it is counted as unparsed and gets no script answer.
The C pack counts what the code shows and no more. An allocation is checked when the first statement
after it that names the result tests it: an `if` or `while` condition, `assert`, a comparison, `?:`, or a
macro named for checking such as `CHECK_ALLOC(p)`. Returning the result hands the check to the caller,
and is not judged. A function is judged for `static` only when no header of the repo declares it, no
other `.c` file declares it, it is not `main`, and no macro of the project's stands in its declaration,
where an export macro such as `PyMODINIT_FUNC` may give it its linkage. A format is a literal when it is a
string, a macro in capitals or a translated string, `_("...")`. An array declared in a function is a
variable-length array when its size names something other than a macro, an enumerator or a `sizeof`.
A `goto` to a label such as `fail`, `out` or `cleanup` is a cleanup jump; one to `retry` or `again` is
not. A local variable is declared after statements when a statement of its own block comes before it;
a macro alone on a line, such as `Py_BEGIN_ALLOW_THREADS`, is not counted as one.

The C++ pack judges only what it can see whole. A method that does not say `override` is counted as
unmarked only when a base class the repo defines declares a virtual method of its name; without the
base it cannot be known to override. A constructor converts when it takes one argument, the rest having
defaults, and is not a copy, move, list or variadic one; an implicit one with `NOLINT` on its line is an
exception its author made and is not counted. A function defined in a source file counts for CPP-07
when no other file of the repo declares it, it is not an entry point such as `main` or
`LLVMFuzzerTestOneInput`, and no macro of the project's stands in its declaration. A `new` handed
straight to a smart pointer, `std::unique_ptr<T>(new T)` or `p.reset(new T)`, is owned by it, and a
placement new is not counted. A C cast is a type in brackets before an operand where no call can stand;
`(void)x` is not counted. An accessor is a method with no parameter that returns a value and is named
`get`, `is` or `has` or after one of its class's data members (`count()` for `count_`); one that hands
out a reference or a pointer that is not `const` is meant to change the object. A test file's framework
is known by its includes, then by the headers of the repo it includes, then by a macro only googletest
defines.

C settles five: every parameter and result has a declared type, and there are no classes, no
inheritance, no exceptions and no comprehensions. C++ settles one: every parameter and result has a
declared type.

## Finding what the team avoids

An absence is reported only after a script has searched every in-scope file. Candidates come from four
places: your seed list, rules stated in docs and comments, model proposals, and options that almost
never win a settled question. A model-proposed pattern must compile, must match its own example line
and must not match an empty line. For Python, C, C++, Go and Rust, comments and literals are blanked
before matching, so a pattern finds code only. For other languages only whole-line comments are skipped.

Labels: `Prohibited (declared)`, `Not used (verified)`, `Rare (exceptions listed)`,
`Rarely used (sampled)`. Absence is not intent, so nothing is called an agreed prohibition until a
person confirms it at Checkpoint B.

## Model modes

- `http`: the script calls `POST {endpoint}/chat/completions` on any OpenAI-compatible endpoint.
- `files`: the script writes each prompt to `calls/in/<id>.txt` with a one-line wrapper prompt beside it.
  An agent CLI answers into `calls/out/<id>.txt`. Run the stage again to pick the answers up.
- `mock`: a deterministic stand-in for tests and the demo.

## Known failure modes

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Few NA answers and many anchor rejects | The model reports the language's usual convention, not the file's. | Lower `max_questions`. Add a second NA line to the prompt example. |
| Later units get fewer answers | Attention fades across a long input. | Lower `max_units`. The retry already halves the batch. |
| Answers stop mid-list | The answer hit `max_output_tokens`. | The complete lines are kept and the rest is retried with half the units. Raise `max_output_tokens` or lower `max_units`. |
| Formatter output reported as a team choice | A tool enforces the style. | Read section 4 of the standard; mapping linter rules to questions is on the backlog. |
| Vendored or generated code in results | Exclusion globs are incomplete. | Fix at Checkpoint A. |
| A "Not used" item is wrong | The pattern is too narrow. | Prefer seed patterns written by people. Confirm at Checkpoint B. |
| Near-duplicate rules | A promoted question overlaps a core one, or two lenses noted the same habit. | Drop one at Checkpoint B. |
| Rule text reads as generic advice | The drafting model ignored the item's code. | The draft gate rejects it and falls back to plain script text, marked in the standard. |
