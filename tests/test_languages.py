"""Reading C, C++, Go and Rust: the lexers that find comments and literals, and what is built on them."""

import csv
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from stdx import cargo, cbuild, lang_c, lang_cfamily, lang_cpp, lang_go, lang_rust, pack_rust
from stdx.cli import main
from stdx.inventory import header_language
from stdx.languages import masked_lines, repo_answers
from stdx.lexing import code_lines, comments, mask, tokens
from stdx.util import read_json, read_jsonl, read_text

LEGACY_C = """#include <string.h>
/* strcpy(a, b) was used here once */
void copy_name(char *d, const char *s)
{
    const char *why = "never call strcpy(x, y)";
    strcpy(d, s); // strcpy(d, s) is the one real call
}
"""
MAIN_GO = """package main

// panic("in a comment") must not count.
func runAll() {
	msg := `panic("in a raw string")`
	_ = "panic(\"in a string\")"
	panic(msg)
}
"""
LIB_RS = """/// Never call `x.unwrap()` here.
pub fn first_byte(v: &[u8]) -> u8 {
    let note = "v.first().unwrap()";
    /* v.first().unwrap() /* nested .unwrap() */ still a comment */
    *v.first().unwrap()
}
"""
UTIL_CPP = """// delete buffer; in a comment
void dropBuffer(int *buffer)
{
    const char *text = R"(delete buffer;)";
    delete buffer;
}
"""
SEEDS = [
    ("S-C", "c", "unbounded copies", r"\bstrcpy\s*\(", "strcpy(d, s);"),
    ("S-GO", "go", "panics", r"\bpanic\(", "panic(err)"),
    ("S-RS", "rust", "unwrap", r"\.unwrap\(\)", "x.unwrap()"),
    ("S-CPP", "cpp", "raw delete", r"\bdelete\s+\w+", "delete p;"),
]


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="stdx-lang-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def write_repo(self, files, extra=""):
        """Write files into one repo, with a config that reads every language in it. Returns the config path."""
        for name, text in files.items():
            target = self.tmp / "repo" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        config = self.tmp / "stdx.toml"
        config.write_text(
            'min_files_per_language = 1\nrecency_months = 0\n[[repos]]\nname = "a"\npath = "repo"\n'
            '[thresholds]\nmin_evidence_units = 1\nmin_files_per_repo = 1\n[model]\nmode = "mock"\n' + extra
        )
        return str(config)


def kinds(text, lang):
    return [(kind, text[start:end]) for kind, start, end in tokens(text, lang)]


class MaskTest(unittest.TestCase):
    """Whatever the language, blanking keeps every line and every column where it was."""

    SAMPLES = {
        "c": 'int a; /* one\n two */ char *s = "x\\"y"; // end\r\nint b;\n',
        "cpp": 'auto r = R"tag(a "quoted" ) part)tag"; int n = 1\'000;\n',
        "go": "x := `raw\n// not a comment\n` // real\ny := '\\''\n",
        "rust": "/* a /* nested */ still */ let s = r#\"a \"b\" c\"#; let c = 'x'; // t\n",
    }

    def test_length_lines_and_columns_are_kept(self):
        for lang, text in self.SAMPLES.items():
            with self.subTest(lang=lang):
                masked = mask(text, lang)
                self.assertEqual(len(masked), len(text))
                self.assertEqual(len(code_lines(text, lang)), len(text.splitlines()))
                for before, after in zip(text.splitlines(), code_lines(text, lang)):
                    self.assertEqual(len(before), len(after))
                # code outside comments and literals is untouched
                for index, char in enumerate(masked):
                    self.assertIn(char, (text[index], " "))

    def test_code_is_kept_and_text_is_blanked(self):
        first_line = mask('strcpy(a, b); // strcpy(c, d)\ns = "strcpy(";', "c").split("\n")[0]
        self.assertEqual(first_line.rstrip(), "strcpy(a, b);")
        self.assertNotIn("strcpy", mask('s = "strcpy(";', "c"))
        self.assertNotIn("unwrap", mask('let s = "x.unwrap()"; // y.unwrap()', "rust"))
        self.assertIn("unwrap", mask("let s = x.unwrap(); // y", "rust"))
        self.assertNotIn("panic", mask("s := `panic(1)` // panic(2)", "go"))


class CLexerTest(unittest.TestCase):
    def test_comments_and_literals_do_not_hide_inside_each_other(self):
        text = 'a = "/* not a comment */"; /* "not a string" */ b = \'"\'; // tail "x"'
        self.assertEqual(
            kinds(text, "c"),
            [
                ("string", '"/* not a comment */"'),
                ("comment", '/* "not a string" */'),
                ("char", "'\"'"),
                ("comment", '// tail "x"'),
            ],
        )

    def test_a_line_comment_runs_on_over_a_backslash_newline(self):
        text = "// first \\\n   still comment\nint x;"
        self.assertEqual(kinds(text, "c"), [("comment", "// first \\\n   still comment")])

    def test_raw_strings_end_only_at_their_own_tag(self):
        text = 'auto s = R"sql(select ")" from t)sql"; int y;'
        self.assertEqual(kinds(text, "cpp"), [("string", 'R"sql(select ")" from t)sql"')])
        self.assertTrue(mask(text, "cpp").rstrip().endswith("int y;"))

    def test_a_raw_string_tag_may_hold_quotes(self):
        text = 'const char *doc = R"""(\n    i : in the range [0, `.count`).\n)""";\nint y;'
        self.assertEqual(kinds(text, "cpp"), [("string", 'R"""(\n    i : in the range [0, `.count`).\n)"""')])
        self.assertTrue(mask(text, "cpp").rstrip().endswith("int y;"))

    def test_a_cpp_literal_keeps_its_suffix_and_a_c_literal_has_none(self):
        text = 'auto a = "x"_a; auto b = "t"sv; auto c = \'c\'_ch; printf("%"PRIu64"\\n", v);'
        self.assertEqual([literal for _, literal in kinds(text, "cpp")], ['"x"_a', '"t"sv', "'c'_ch", '"%"', '"\\n"'])
        self.assertEqual([literal for _, literal in kinds(text, "c")], ['"x"', '"t"', "'c'", '"%"', '"\\n"'])
        self.assertEqual(kinds('auto d = R"(raw)"_r;', "cpp"), [("string", 'R"(raw)"_r')])

    def test_a_digit_separator_does_not_open_a_character_literal(self):
        text = "int n = 1'000'000; char c = 'x';"
        self.assertEqual(kinds(text, "cpp"), [("char", "'x'")])

    def test_prefixes_escapes_and_documentation_comments(self):
        text = "/** doc */ /* plain */ /// doc line\n//! inner\n//// banner\n/**/ L\"wide\" u8'c' '\\''"
        self.assertEqual(
            [kind for kind, _ in kinds(text, "c")],
            ["doc", "comment", "doc", "doc", "comment", "comment", "string", "char", "char"],
        )

    def test_an_unclosed_block_comment_runs_to_the_end_of_the_file(self):
        self.assertEqual(mask("int a; /* never closed\nint b;", "c").strip(), "int a;")

    def test_an_apostrophe_in_prose_is_not_a_literal(self):
        self.assertEqual(kinds("#error this can't work\nint a;", "c"), [])


class GoLexerTest(unittest.TestCase):
    def test_raw_strings_span_lines_and_hold_anything(self):
        text = 'q := `select "a" // b\n/* c */ \\`\nx := 1 // done'
        self.assertEqual(kinds(text, "go"), [("string", '`select "a" // b\n/* c */ \\`'), ("comment", "// done")])

    def test_runes_and_interpreted_strings(self):
        text = "a := '\\''; b := '\"'; c := \"it's // fine\"; d := '\\u00e9'"
        self.assertEqual([kind for kind, _ in kinds(text, "go")], ["char", "char", "string", "char"])

    def test_block_comments_do_not_nest(self):
        text = "/* a /* b */ c := 1 /* d */"
        self.assertEqual(kinds(text, "go"), [("comment", "/* a /* b */"), ("comment", "/* d */")])


class RustLexerTest(unittest.TestCase):
    def test_block_comments_nest(self):
        text = "/* a /* b */ still comment */ let x = 1; /* c */"
        self.assertEqual(
            kinds(text, "rust"), [("comment", "/* a /* b */ still comment */"), ("comment", "/* c */")]
        )

    def test_raw_strings_end_at_their_own_number_of_hashes(self):
        text = 'let a = r"no \\ escape"; let b = r##"has "# inside"##; let c = br#"bytes"#;'
        self.assertEqual(
            kinds(text, "rust"),
            [("string", 'r"no \\ escape"'), ("string", 'r##"has "# inside"##'), ("string", 'br#"bytes"#')],
        )

    def test_a_lifetime_is_code_and_a_character_is_a_literal(self):
        text = (
            "fn f<'a>(x: &'a str) -> char { let c = 'a'; let q = '\\''; let u = '\\u{1F600}'; "
            "'outer: loop {} }"
        )
        self.assertEqual(kinds(text, "rust"), [("char", "'a'"), ("char", "'\\''"), ("char", "'\\u{1F600}'")])
        masked = mask(text, "rust")
        self.assertIn("<'a>", masked)
        self.assertIn("&'a str", masked)
        self.assertIn("'outer: loop", masked)

    def test_strings_may_span_lines_and_raw_identifiers_are_not_strings(self):
        text = 'let s = "first\nsecond \\" third"; let r#type = 1; let b = b\'x\'; let z = b"bytes";'
        self.assertEqual([kind for kind, _ in kinds(text, "rust")], ["string", "char", "string"])
        self.assertIn("r#type", mask(text, "rust"))

    def test_documentation_comments_are_told_apart(self):
        text = (
            "//! crate doc\n/// item doc\n// plain\n//// banner\n"
            "/** block doc */ /*! inner */ /* plain */ /***/ /**/"
        )
        self.assertEqual(
            [kind for kind, _ in kinds(text, "rust")],
            ["doc", "doc", "comment", "comment", "doc", "doc", "comment", "comment", "comment"],
        )


C_API_H = """#ifndef ORDERS_H
#define ORDERS_H
#ifdef __cplusplus
extern "C" {
class OnlySeenByCxx;
#endif
/* a class of orders; see std::vector in the C++ wrapper */
struct order { int class_id; };
int order_load(struct order *order, const char *template_name);
#ifdef __cplusplus
}
#endif
#endif
"""


class HeaderLanguageTest(Tmp):
    def test_what_a_c_compiler_would_refuse_makes_a_header_cpp(self):
        for code in (
            "class Order {\npublic:\n    int id;\n};\n",
            "namespace shop {\nint load();\n}\n",
            "template <typename T> T twice(T value);\n",
            "#include <vector>\nint load();\n",
            "struct Order { std::string name; };\n",
            "enum class Kind { fast, slow };\n",
        ):
            self.assertEqual(header_language(code, {"c"}), "cpp", code)

    def test_a_c_header_stays_c_whatever_it_keeps_for_cpp_callers(self):
        # what stands under #ifdef __cplusplus, in a comment or in a name is not C++ code
        self.assertEqual(header_language(C_API_H, {"c"}), "c")
        self.assertEqual(header_language(C_API_H, {"c", "cpp"}), "c")
        # its extern "C" wrapper says it is written for C, even in a directory of C++
        self.assertEqual(header_language(C_API_H, {"cpp"}), "c")
        self.assertEqual(header_language("#define ORDERS_MAX 8\n", {"cpp"}), "cpp")
        self.assertEqual(header_language("#include <stdint.h>\nint class_of(int klass);\n", set()), "c")

    def test_a_header_that_could_be_either_goes_with_its_directory(self):
        plain = "#define ORDERS_MAX 8\nint order_count(void);\n"
        files = {
            "core/orders.h": plain, "core/orders.cpp": "int order_count() { return 0; }\n", "core/c_api.h": C_API_H,
            "legacy/orders.h": plain, "legacy/orders.c": "int order_count(void) { return 0; }\n",
            "mixed/orders.h": plain, "mixed/a.c": "int a;\n", "mixed/b.cc": "int b;\n",
            "include/shop/orders.h": plain, "include/shop/store.h": "namespace shop { class Store; }\n",
            "include/c_api/orders.h": plain, "include/c_api/store.h": C_API_H,
        }
        config = self.write_repo(files)
        self.assertEqual(main(["--config", config, "inventory"]), 0)
        inventory = json.loads((self.tmp / "stdx-work" / "inventory" / "a.json").read_text())
        langs = {f["path"]: f["lang"] for f in inventory["files"] if f["path"].endswith(".h")}
        self.assertEqual(
            langs,
            {
                "core/orders.h": "cpp",  # beside C++ sources
                "core/c_api.h": "c",  # the C interface of a C++ library
                "legacy/orders.h": "c",
                "mixed/orders.h": "c",  # beside both, and nothing in it needs C++
                "include/shop/orders.h": "cpp",  # a directory of headers follows the headers that show C++
                "include/shop/store.h": "cpp",
                "include/c_api/orders.h": "c",
                "include/c_api/store.h": "c",
            },
        )


class AvoidSearchTest(Tmp):
    FILES = {"src/legacy.c": LEGACY_C, "src/main.go": MAIN_GO, "src/lib.rs": LIB_RS, "src/util.cpp": UTIL_CPP}

    def test_a_pattern_is_searched_in_code_not_in_comments_or_strings(self):
        seeds = self.tmp / "seeds.csv"
        with open(seeds, "w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["id", "lang", "what", "pattern", "example", "severity", "allowed_in", "scope", "note"])
            writer.writerows([*seed, "high", "", "code", ""] for seed in SEEDS)
        config = self.write_repo(self.FILES, f'[paths]\navoid_seeds = "{seeds.as_posix()}"\n')
        self.assertEqual(main(["--config", config, "run-all", "--no-checkpoints"]), 0)
        found = {v["id"]: v for v in read_jsonl(self.tmp / "stdx-work" / "avoid" / "verified.jsonl")}
        where = {key: [(e["path"], e["line"]) for e in found[key]["exceptions"]] for key in found if key[:2] == "S-"}
        self.assertEqual(
            where,
            {
                "S-C": [("src/legacy.c", 6)],
                "S-GO": [("src/main.go", 7)],
                "S-RS": [("src/lib.rs", 5)],
                "S-CPP": [("src/util.cpp", 5)],
            },
        )

    def test_answers_about_these_languages_say_whether_their_anchor_is_code(self):
        config = self.write_repo(self.FILES)
        self.assertEqual(main(["--config", config, "run-all", "--no-checkpoints"]), 0)
        answers = read_jsonl(self.tmp / "stdx-work" / "obs" / "answers.jsonl")
        for lang in ("c", "cpp", "go", "rust"):
            places = {a["anchor_in"] for a in answers if a["lang"] == lang and a["line"]}
            self.assertTrue(places and places <= {"code", "comment_or_string"}, (lang, places))
        # the Rust file opens with a documentation comment, and that is where the mock's first word is
        self.assertIn("comment_or_string", {a["anchor_in"] for a in answers if a["lang"] == "rust"})

    def test_a_language_without_a_lexer_has_no_masked_lines(self):
        self.assertIsNone(masked_lines("ruby", "puts 1 # two"))
        self.assertEqual(masked_lines("python", "x = 1  # two"), ["x = 1       "])
        self.assertEqual(masked_lines("go", "x := 1 // two"), ["x := 1       "])


SERVER_GO = """// Package server answers requests.
package server

import (
	"context"
	"fmt"
	str "strings"

	. "example.com/dsl"
	_ "example.com/driver"
)

import "os"

// MaxConns bounds the pool.
const MaxConns = 8

const (
	stateIdle = iota
	stateBusy
)

var (
	errClosed,
	errBusy error
	debug = os.Getenv("DEBUG") != "{"
)

// Server serves.
type Server struct {
	Addr     string `json:"addr"`
	conns    map[string]*conn
	ctx, bg  context.Context
	onClose  func(err error) bool
	sync.Mutex
}

type (
	// Handler handles one request.
	Handler interface {
		Serve(ctx context.Context, req *Request) (resp *Response, err error)
		io.Closer
		Close() error
	}
	handlerFunc func(context.Context, *Request) (*Response, error)
	Pair[K comparable, V any] struct{ Key K; Val V }
	grid [4][4]int
)

// New returns a server
// listening on addr.
func New(addr string, opts ...Option) (*Server, error) {
	s := &Server{Addr: addr, conns: map[string]*conn{}}
	return s, nil
}

//go:noinline
func (s *Server) serveOne(ctx context.Context, c *conn, retries, limit int) (n int, err error) {
	if c == nil {
		return 0, fmt.Errorf("serve %s: %w", s.Addr, errClosed)
	}
	text := `}} not the end {{`
	return len(text), nil
}

func (Server) String() string { return "server" }

func Map[T, U any](xs []T, f func(T) U) []U {
	out := make([]U, 0, len(xs))
	return out
}

func handler() func(w Writer, r *Request) interface{ Done() } {
	return nil
}

func asm(x uint64) uint64
"""


class GoScanTest(unittest.TestCase):
    def setUp(self):
        self.found = lang_go.scan(SERVER_GO)
        self.functions = {f["name"]: f for f in self.found["functions"]}
        self.types = {t["name"]: t for t in self.found["types"]}

    def test_package_and_imports(self):
        self.assertEqual(self.found["package"], "server")
        self.assertEqual(
            [(i["path"], i["alias"], i["line"]) for i in self.found["imports"]],
            [
                ("context", "", 5),
                ("fmt", "", 6),
                ("strings", "str", 7),
                ("example.com/dsl", ".", 9),
                ("example.com/driver", "_", 10),
                ("os", "", 13),
            ],
        )

    def test_functions_methods_and_their_lines(self):
        lines = {name: (f["receiver"], f["line"], f["end"]) for name, f in self.functions.items()}
        self.assertEqual(
            lines,
            {
                "New": ("", 52, 55),
                "serveOne": ("Server", 58, 64),
                "String": ("Server", 66, 66),
                "Map": ("", 68, 71),
                "handler": ("", 73, 75),
                "asm": ("", 77, 77),
            },
        )
        self.assertIsNone(self.functions["asm"]["body"])
        self.assertEqual(self.functions["serveOne"]["receiver_name"], "s")
        self.assertEqual(self.functions["String"]["receiver_name"], "")
        self.assertTrue(self.functions["New"]["exported"])
        self.assertFalse(self.functions["serveOne"]["exported"])

    def test_parameters_and_results_share_types_the_way_go_does(self):
        serve = self.functions["serveOne"]
        self.assertEqual(
            serve["params"], [("ctx", "context.Context"), ("c", "*conn"), ("retries", "int"), ("limit", "int")]
        )
        self.assertEqual(serve["results"], [("n", "int"), ("err", "error")])
        self.assertEqual(self.functions["New"]["params"], [("addr", "string"), ("opts", "...Option")])
        self.assertEqual(self.functions["New"]["results"], [("", "*Server"), ("", "error")])
        self.assertEqual([name for name, _ in self.functions["Map"]["params"]], ["xs", "f"])
        self.assertEqual(len(self.functions["handler"]["results"]), 1)

    def test_types_with_their_fields_and_methods(self):
        kinds = {name: t["kind"] for name, t in self.types.items()}
        self.assertEqual(
            kinds,
            {"Server": "struct", "Handler": "interface", "handlerFunc": "other", "Pair": "struct", "grid": "other"},
        )
        self.assertEqual(
            [(name, kind) for name, kind, _ in self.types["Server"]["fields"]],
            [
                ("Addr", "string"),
                ("conns", "map[string]*conn"),
                ("ctx", "context.Context"),
                ("bg", "context.Context"),
                ("onClose", "func(err error)bool"),
            ],
        )
        self.assertEqual(self.types["Handler"]["methods"], ["Serve", "Close"])
        self.assertEqual([name for name, _, _ in self.types["Pair"]["fields"]], ["Key", "Val"])

    def test_constants_and_variables_in_groups_and_alone(self):
        values = [(v["name"], v["kind"], v["line"]) for v in self.found["values"]]
        self.assertEqual(
            values,
            [
                ("MaxConns", "const", 16),
                ("stateIdle", "const", 19),
                ("stateBusy", "const", 20),
                ("errClosed", "var", 24),
                ("errBusy", "var", 25),
                ("debug", "var", 26),
            ],
        )

    def test_documentation_is_the_comment_directly_above_and_not_a_directive(self):
        docs = self.found["docs"]
        self.assertIn("New returns a server", docs[52])
        self.assertIn("listening on addr.", docs[52])
        self.assertIn(16, docs)  # MaxConns
        self.assertIn(30, docs)  # Server
        self.assertIn(40, docs)  # Handler, inside a type group
        self.assertNotIn(58, docs)  # only //go:noinline stands above serveOne
        self.assertNotIn(66, docs)


NAMES_GO = """package store

const MaxOpenConns, default_timeout, RETRY_LIMIT = 8, 30, 3

type recordSet struct{}
type Row_Buffer struct{}

// LoadRecords reads all records.
func LoadRecords(dbPath string, maxRows int) (rowCount int, err error) {
	firstRow, second_row := 1, 2
	var lastSeen, x int
	for rowIndex := range maxRows {
		_ = rowIndex + firstRow + second_row + lastSeen + x
	}
	return 0, nil
}

func save_records() {}

func (r *recordSet) Close() error { return nil }

func SaveAll() {}
"""


class GoMeasureTest(Tmp):
    def options(self, text, path="store.go"):
        found = {}
        for qid, option, line, anchor in lang_go.measure(text, path)["answers"]:
            found.setdefault(qid, {})[option] = (line, anchor)
        return found

    def test_names_are_judged_by_their_word_breaks_not_their_first_letter(self):
        found = self.options(NAMES_GO)
        # LoadRecords and SaveAll are MixedCaps whatever their first letter; Close is one word and says nothing
        self.assertEqual(found["NAM-01"], {"camelCase": (9, "LoadRecords"), "snake_case": (18, "save_records")})
        self.assertEqual(set(found["NAM-02"]), {"camelCase", "snake_case"})
        self.assertEqual(found["NAM-02"]["snake_case"], (10, "second_row"))
        self.assertEqual(found["NAM-03"], {"PascalCase": (5, "recordSet"), "other": (6, "Row_Buffer")})
        self.assertEqual(
            found["NAM-04"],
            {
                "same_as_variables": (3, "MaxOpenConns"),
                "other": (3, "default_timeout"),
                "UPPER_SNAKE": (3, "RETRY_LIMIT"),
            },
        )

    def test_every_answer_cites_a_line_that_holds_its_anchor(self):
        lines = NAMES_GO.splitlines()
        for qid, option, line, anchor in lang_go.measure(NAMES_GO, "store.go")["answers"]:
            if line:
                self.assertIn(anchor, lines[line - 1], (qid, option))

    def test_documentation_is_counted_over_exported_functions(self):
        self.assertEqual(self.options(NAMES_GO)["DOC-01"], {"some": (9, "LoadRecords")})
        documented = "package a\n\n// Run runs.\nfunc Run() {}\n\nfunc helper() {}\n"
        self.assertEqual(self.options(documented)["DOC-01"], {"all_or_nearly_all": (4, "Run")})
        self.assertEqual(self.options("package a\n\nfunc Run() {}\n")["DOC-01"], {"none": (0, "")})
        self.assertNotIn("DOC-01", self.options("package a\n\nfunc helper() {}\n"))

    def test_names_the_testing_package_requires_are_not_the_teams_choice(self):
        test_file = "package a\n\nfunc TestLoad_EmptyFile(t *testing.T) {}\nfunc ExampleServer_Close() {}\n"
        self.assertNotIn("NAM-01", self.options(test_file, "load_test.go"))
        self.assertNotIn("DOC-01", self.options(test_file, "load_test.go"))
        self.assertEqual(lang_go.plain_file_name("net/sock_linux_amd64_test.go"), "net/sock.go")
        self.assertEqual(lang_go.plain_file_name("http_client_test.go"), "http_client.go")

    def test_function_lengths_symbols_and_imports(self):
        measured = lang_go.measure(SERVER_GO, "server.go")
        self.assertEqual(measured["function_lines"], [4, 7, 1, 4, 3])
        self.assertIn("func (Server) serveOne(ctx, c, retries, limit)", measured["symbols"])
        self.assertIn("type Handler interface", measured["symbols"])
        self.assertEqual(measured["imports"][:3], ["context", "fmt", "strings"])

    def test_a_go_repo_is_measured_by_script_and_the_language_settles_what_it_settles(self):
        files = {"store/store.go": NAMES_GO, "store/store_linux_test.go": "package store\n", "server.go": SERVER_GO}
        config = self.write_repo(files)
        self.assertEqual(main(["--config", config, "run-all", "--no-checkpoints"]), 0)
        work = self.tmp / "stdx-work"
        script = [a for a in read_jsonl(work / "metrics" / "a.answers.jsonl") if a["lang"] == "go"]
        self.assertLessEqual({"NAM-01", "NAM-02", "NAM-03", "NAM-04", "DOC-01"}, {a["qid"] for a in script})
        asked = {q for call in read_jsonl(work / "plan" / "calls.jsonl") if call["lang"] == "go" for q in call["qids"]}
        self.assertFalse(asked & {"NAM-01", "NAM-02", "NAM-03", "NAM-04", "DOC-01", "TYP-01", "TST-01", "DEP-05"})
        self.assertTrue(asked)  # the questions that need reading are still put to the model
        standard = (work / "out" / "CODING_STANDARD.md").read_text()
        self.assertIn("### Questions a language settles", standard)
        self.assertIn("| go | TYP-01 How much of the code has type annotations? | Go is statically typed", standard)
        self.assertIn("| go | TST-01 Where do tests live? |", standard)


def go_file_with_functions(count):
    """Return a Go file with a header and count documented functions of ten lines each."""
    header = '// Copyright notice.\n\npackage big\n\nimport (\n\t"fmt"\n\t"os"\n)\n'
    body = "".join(
        f"\n// step{i:02d}Value explains itself.\n//go:noinline\nfunc step{i:02d}Value(n int) int {{\n"
        + "\tn += len(os.Args) // {\n" * 6
        + "\treturn n\n}\n"
        for i in range(count)
    )
    return header + body


class GoChunkTest(Tmp):
    def test_a_large_file_is_cut_at_declarations_and_keeps_its_imports(self):
        text = go_file_with_functions(12)
        lines = text.splitlines()
        header_end, spans = lang_go.chunk(text, 150)
        self.assertEqual(lines[header_end - 1], ")")  # the header runs to the end of the imports
        self.assertGreater(len(spans), 3)
        self.assertEqual(spans[0][0], header_end + 1)
        self.assertEqual(spans[-1][1], len(lines))
        for (_, last), (first, _) in zip(spans, spans[1:]):
            self.assertEqual(first, last + 1)  # nothing is left out and nothing is shown twice
            self.assertRegex(lines[first - 1], r"^// step\d\dValue explains itself\.$")

    def test_one_function_larger_than_a_chunk_is_cut_by_lines(self):
        text = "package big\n\nfunc huge() {\n" + "\tprintln(1)\n" * 400 + "}\n"
        header_end, spans = lang_go.chunk(text, 200)
        self.assertEqual(header_end, 1)
        self.assertGreater(len(spans), 2)
        self.assertEqual((spans[0][0], spans[-1][1]), (2, len(text.splitlines())))

    def test_the_pipeline_shows_later_chunks_with_the_header_and_answers_still_resolve(self):
        config = self.write_repo({"big.go": go_file_with_functions(40)}, "[call]\nmax_unit_tokens = 300\n")
        self.assertEqual(main(["--config", config, "run-all", "--no-checkpoints"]), 0)
        work = self.tmp / "stdx-work"
        units = [u for u in read_jsonl(work / "plan" / "units.jsonl") if u["path"] == "big.go"]
        self.assertGreater(len(units), 1)
        later = [u for u in units if u["start"] > 9]
        self.assertTrue(later and all(u["header_end"] == 8 for u in later))
        self.assertEqual(read_jsonl(work / "obs" / "rejects.jsonl"), [])


class GoGraphTest(Tmp):
    FILES = {
        "go.mod": "module example.com/shop\n\ngo 1.22\n",
        "cmd/shop/main.go": (
            'package main\n\nimport (\n\t"example.com/shop/api"\n\t"example.com/shop/internal/store"\n)\n'
        ),
        "api/api.go": 'package api\n\nimport (\n\t"fmt"\n\n\t"example.com/shop/internal/store"\n)\n',
        "api/api_test.go": 'package api_test\n\nimport "example.com/shop/api"\n',
        "internal/store/store.go": 'package store\n\nimport "database/sql"\n',
        "tools/gen/go.mod": "module example.com/gen\n",
        "tools/gen/main.go": 'package main\n\nimport "example.com/shopping/api"\n',
    }

    def test_imports_between_the_repos_own_packages_are_resolved_through_go_mod(self):
        self.write_repo(self.FILES)
        imports = {
            path: lang_go.measure(text, path)["imports"] for path, text in self.FILES.items() if path.endswith(".go")
        }
        edges, cycles = lang_go.repo_graph(self.tmp / "repo", imports)
        self.assertEqual(
            edges,
            {
                "cmd/shop": {"api", "internal/store"},
                "api": {"internal/store"},  # the external test package importing api is not an edge to itself
                "internal/store": set(),
                "tools/gen": set(),  # example.com/shopping is another module, not this one with a longer name
            },
        )
        self.assertEqual(cycles, [])

    def test_a_cycle_is_reported_and_no_edge_is_guessed_without_a_module_path(self):
        imports = {"a/a.go": ["m/b"], "b/b.go": ["m/a"], "c/c.go": ["m/a", "fmt"]}
        edges, cycles = lang_go.import_graph(imports, {"": "m"})
        self.assertEqual(cycles, [["a", "b"]])
        self.assertEqual(edges["c"], {"a"})
        self.assertIsNone(lang_go.repo_graph(self.tmp, imports))

    def test_the_outline_tells_the_architecture_lens_about_the_graph(self):
        config = self.write_repo(self.FILES)
        for stage in ("inventory", "measure"):
            self.assertEqual(main(["--config", config, stage]), 0)
        outline = (self.tmp / "stdx-work" / "plan" / "outline" / "a.txt").read_text()
        self.assertIn("GO IMPORT GRAPH: 4 packages, 3 internal imports, 0 import cycles", outline)
        self.assertIn("most imported: internal/store (by 2 packages)", outline)


IDIOMS_GO = """package orders

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"sync"
	"unsafe"
)

// TODO(maria): split this file. See SHOP-142.
// FIXME this leaks

// ---------- loading ----------

type Order struct {
	UserID    string
	ApiKey    string
	isPaid    bool
	Cancelled bool
	ctx       context.Context
}

func (o *Order) Load(ctx context.Context, orderID string) (found bool, err error) {
	if err := o.fetch(ctx); err != nil {
		return false, fmt.Errorf("load %s: %w", orderID, err)
	}
	if errors.Is(err, ErrMissing) || err == ErrGone {
		return false, err
	}
	return true, nil
}

func (self *Order) fetch(ctx context.Context) error {
	var wg sync.WaitGroup
	go func() { wg.Done() }()
	var anything interface{} = unsafe.Sizeof(self)
	_ = anything //nolint:errcheck // the size is only logged
	slog.Info("fetched") //nolint
	return fmt.Errorf("fetch failed: %v", errBase)
}

func process(retries int, ctx context.Context) any {
	panic("unreachable")
}

func init() {}
"""
IDIOMS_TEST_GO = """package orders_test

import (
	"testing"

	"github.com/stretchr/testify/require"
)

func TestLoad(t *testing.T) {
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) { require.NoError(t, tc.err) })
	}
}

func TestLoad_MissingOrder(t *testing.T) {}
"""


class GoPackTest(Tmp):
    def options(self, text, path):
        found = {}
        for qid, option, line, anchor in lang_go.measure(text, path)["answers"]:
            found.setdefault(qid, {})[option] = (line, anchor)
        return found

    def test_what_the_code_does_is_read_off_its_declarations(self):
        found = self.options(IDIOMS_GO, "orders.go")
        self.assertEqual(found["GO-01"], {"all_capitals": (18, "UserID"), "title_case": (19, "ApiKey")})
        self.assertEqual(found["GO-02"], {"one_or_two_letters": (25, "o"), "self_or_this": (35, "self")})
        self.assertEqual(
            {option: anchor for option, (_, anchor) in found["GO-03"].items()},
            {
                "wrapped_with_w": "fmt.Errorf(",
                "returned_as_is": "return false, err",
                "formatted_without_w": "fmt.Errorf(",
            },
        )
        self.assertEqual(
            found["GO-04"], {"errors_is_or_as": (29, "errors.Is("), "direct_comparison": (29, "err == ErrGone")}
        )
        self.assertEqual(found["GO-05"], {"panics": (45, "panic(")})
        self.assertEqual(set(found["GO-06"]), {"first_parameter", "later_parameter", "stored_in_struct"})
        self.assertEqual(found["GO-06"]["stored_in_struct"], (22, "ctx"))
        self.assertEqual(found["GO-07"], {"named_results": (25, "Load"), "unnamed_results": (35, "fetch")})
        self.assertEqual(found["GO-08"], {"init_function": (48, "init")})
        self.assertEqual(set(found["GO-09"]), {"any", "interface_braces"})
        self.assertEqual(found["GO-10"], {"slog": (7, "log/slog")})
        self.assertEqual(found["GO-11"], {"wait_group": (37, "go func")})
        self.assertEqual(found["GO-12"], {"unsafe": (9, "unsafe")})
        self.assertEqual(found["NAM-07"], {"prefixed": (20, "isPaid"), "not_prefixed": (25, "found")})

    def test_comments_answer_the_questions_about_markers_banners_and_suppressions(self):
        found = self.options(IDIOMS_GO, "orders.go")
        self.assertEqual(set(found["DOC-07"]), {"with_owner_or_ticket", "bare"})
        self.assertEqual(found["DOC-07"]["bare"][0], 13)
        self.assertEqual(found["DOC-09"], {"used": (15, "// ---------- loading ----------")})
        self.assertEqual(set(found["SEC-06"]), {"with_reason", "without_reason"})
        self.assertEqual((found["SEC-06"]["with_reason"][0], found["SEC-06"]["without_reason"][0]), (39, 40))
        plain = self.options("package a\n\n// A table:\n//\t------  ------\nfunc run() {}\n", "a.go")
        self.assertEqual(plain["DOC-07"], {"none_present": (0, "")})
        self.assertEqual(plain["DOC-09"], {"not_used": (0, "")})  # a table rule is not a section break
        self.assertEqual(plain["SEC-06"], {"no_suppressions": (0, "")})
        self.assertEqual(plain["GO-05"], {"no_panic": (0, "")})
        self.assertEqual(plain["GO-12"], {"neither": (0, "")})

    def test_test_files_answer_the_questions_about_tests_and_not_those_about_production_code(self):
        found = self.options(IDIOMS_TEST_GO, "orders_test.go")
        self.assertEqual(found["GO-13"], {"external_test_package": (1, "orders_test")})
        self.assertEqual(found["GO-14"], {"testify": (6, "github.com/stretchr/testify/require")})
        self.assertEqual(found["GO-15"], {"TestName": (9, "TestLoad"), "TestName_Case": (15, "TestLoad_MissingOrder")})
        self.assertEqual(found["TST-06"], {"used": (10, "range")})
        self.assertFalse({"GO-03", "GO-05", "GO-08", "GO-10", "GO-12"} & set(found))

    def test_every_answer_cites_a_line_that_holds_its_anchor(self):
        for text, path in ((IDIOMS_GO, "orders.go"), (IDIOMS_TEST_GO, "orders_test.go")):
            lines = text.splitlines()
            for qid, option, line, anchor in lang_go.measure(text, path)["answers"]:
                if line:
                    self.assertIn(anchor, lines[line - 1], (qid, option))

    def test_module_questions_are_answered_once_per_module_and_become_rules(self):
        files = {
            "go.mod": (
                "module example.com/shop\n\nrequire example.com/lib v1.2.0\n\nreplace example.com/lib => ../lib\n"
            ),
            "vendor/modules.txt": "# example.com/lib v1.2.0\n",
            "orders/orders.go": IDIOMS_GO,
            "orders/orders_test.go": IDIOMS_TEST_GO,
            "CONTRIBUTING.md": "# Contributing\n\nWrap errors with %w.\n",
        }
        config = self.write_repo(files)
        self.assertEqual(main(["--config", config, "run-all", "--no-checkpoints"]), 0)
        work = self.tmp / "stdx-work"
        answers = {a["qid"]: a for a in read_jsonl(work / "metrics" / "a.answers.jsonl") if a["path"] == "go.mod"}
        self.assertEqual((answers["GO-16"]["option"], answers["GO-17"]["option"]), ("vendored", "replace_used"))
        self.assertEqual((answers["GO-17"]["line"], answers["GO-17"]["anchor"]), (5, "replace"))
        calls = read_jsonl(work / "plan" / "calls.jsonl")
        asked_of_code = {q for call in calls if call["role"] != "doc" for q in call["qids"]}
        self.assertFalse({q for q in asked_of_code if q.startswith("GO-")})  # no model call for the pack
        # the contributor guide of a Go repo may state Go rules, so it is asked about them
        self.assertIn("GO-03", {q for call in calls if call["role"] == "doc" for q in call["qids"]})
        standard = (work / "out" / "CODING_STANDARD.md").read_text()
        for heading in ("#### GO-16", "#### GO-17", "#### GO-13", "#### GO-10"):
            self.assertIn(heading, standard)


STORE_RS = """//! Keeps orders.
#![forbid(unsafe_code)]
#![warn(missing_docs)]

use std::collections::{HashMap, hash_map::Entry};
use crate::model::{self, Order as Row, *};
pub(crate) use super::errors;

/// The largest batch.
pub const MAX_BATCH: usize = 1 << 6;
static mut COUNTER: u32 = 0;

/// A store of orders.
#[derive(Debug, Clone)]
#[derive(PartialEq)]
pub struct Store<'a, T: Clone = String> {
    pub name: &'a str,
    #[serde(skip)]
    pub(crate) rows: HashMap<u64, Vec<T>>,
    limits: [u8; 1 << 4],
}

struct Unit;
pub struct Pair(pub u32, String);

#[derive(Debug)]
pub enum State {
    Idle = 1 << 0,
    /// Busy with a job.
    Busy { job: u32, started: bool },
    Failed(String, u32),
}

pub trait Load {
    type Item;
    /// Loads one.
    fn load(&self, id: u64) -> Option<Self::Item>;
    fn reload(&mut self) {
        fn helper_inside() {}
    }
}

impl<'a, T: Clone> Load for Store<'a, T> {
    type Item = T;
    fn load(&self, id: u64) -> Option<T> {
        None
    }
}

impl<'a, T: Clone> Store<'a, T> {
    /// Makes a store.
    #[must_use]
    pub fn new(name: &'a str, (width, height): (u32, u32)) -> Self
    where
        T: Default,
    {
        let text = "fn not_a_function() { struct NotAType; }";
        Self { name, rows: HashMap::new(), limits: [0; 16] }
    }

    pub(crate) async unsafe fn raw_get(&self, mut index: usize, _: bool) -> impl Iterator<Item = &T> + '_ {
        unsafe { self.rows.get_unchecked(index) }.iter()
    }
}

impl From<(u8, u8)> for Pair {
    fn from(value: (u8, u8)) -> Self {
        // SAFETY: both halves fit.
        let wide = unsafe { widen(value) };
        Pair(wide, String::new())
    }
}

extern "C" {
    fn widen(value: (u8, u8)) -> u32;
}

macro_rules! make_getter {
    ($name:ident) => {
        fn $name(&self) -> u32 { 0 }
        impl Hidden for Template {}
    };
}

forward_to_deserialize_any! { bool struct enum identifier ignored_any }

cfg_if! {
    if #[cfg(unix)] {
        fn only_on_unix() {}
    }
}

pub mod wire;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn loads_an_order() {
        fn nested_in_a_test() {}
    }

    fn make_store() -> Store<'static> {
        Store::new("s", (1, 1))
    }
}

#[tokio::test]
async fn runs_async() {}
"""


class RustScanTest(unittest.TestCase):
    def setUp(self):
        self.found = lang_rust.scan(STORE_RS)
        self.functions = {(f["name"], f["line"]): f for f in self.found["functions"]}
        self.types = {t["name"]: t for t in self.found["types"]}

    def function(self, name):
        """Return the last function of that name in the fixture."""
        return [f for f in self.found["functions"] if f["name"] == name][-1]

    def test_functions_with_their_scope_visibility_and_lines(self):
        seen = [(f["name"], f["scope"], f["vis"], f["line"], f["end"]) for f in self.found["functions"]]
        self.assertEqual(
            seen,
            [
                ("load", "trait Load", "private", 37, 37),
                ("reload", "trait Load", "private", 38, 40),
                ("helper_inside", "fn reload", "private", 39, 39),
                ("load", "impl Store", "private", 45, 47),
                ("new", "impl Store", "pub", 53, 59),
                ("raw_get", "impl Store", "restricted", 61, 63),
                ("from", "impl Pair", "private", 67, 71),
                ("widen", "", "private", 75, 75),
                ("only_on_unix", "", "private", 89, 89),
                ("loads_an_order", "mod tests", "private", 100, 102),
                ("nested_in_a_test", "fn loads_an_order", "private", 101, 101),
                ("make_store", "mod tests", "private", 104, 106),
                ("runs_async", "", "private", 110, 110),
            ],
        )
        self.assertIsNone(self.function("widen")["body"])
        self.assertIsNone(self.functions[("load", 37)]["body"])
        self.assertEqual(self.function("raw_get")["qualifiers"], {"async", "unsafe"})
        # a function written inside a macro call is read; a macro's template and a list of words are not
        self.assertEqual([f["name"] for f in self.found["functions"] if f["in_macro"]], ["only_on_unix"])

    def test_parameters_are_the_names_a_function_binds(self):
        self.assertEqual(self.function("new")["params"], ["name", "_"])
        self.assertEqual(self.function("raw_get")["params"], ["self", "index", "_"])
        self.assertEqual(self.function("from")["params"], ["value"])
        self.assertEqual(self.function("new")["returns"], "Self")
        self.assertEqual(self.function("make_store")["returns"], "Store<'static>")

    def test_documentation_and_tests_are_recognised(self):
        documented = [(f["name"], f["line"]) for f in self.found["functions"] if f["doc"]]
        self.assertEqual(documented, [("load", 37), ("new", 53)])  # an attribute between does not hide the comment
        tests = [f["name"] for f in self.found["functions"] if f["test"]]
        self.assertEqual(tests, ["loads_an_order", "nested_in_a_test", "make_store", "runs_async"])
        self.assertEqual(self.found["test_spans"], [(95, 107), (99, 102), (109, 110)])

    def test_types_with_fields_variants_and_derives(self):
        kinds = {name: (t["kind"], t["vis"], t["doc"]) for name, t in self.types.items()}
        self.assertEqual(
            kinds,
            {
                "Store": ("struct", "pub", True),
                "Unit": ("struct", "private", False),
                "Pair": ("struct", "pub", False),
                "State": ("enum", "pub", False),
                "Load": ("trait", "pub", False),
            },
        )
        self.assertEqual(
            self.types["Store"]["fields"],
            [("name", "&'astr", 17), ("rows", "HashMap<u64,Vec<T>>", 19), ("limits", "[u8;1<<4]", 20)],
        )
        self.assertEqual(self.types["Store"]["derives"], ["Debug", "Clone", "PartialEq"])
        self.assertEqual(self.types["State"]["variants"], ["Idle", "Busy", "Failed"])

    def test_constants_modules_impls_and_uses(self):
        self.assertEqual(
            [(v["kind"], v["name"], v["vis"], v["doc"]) for v in self.found["values"]],
            [("const", "MAX_BATCH", "pub", True), ("static", "COUNTER", "private", False)],
        )
        self.assertEqual(
            [(m["name"], m["inline"], m["test"]) for m in self.found["mods"]],
            [("wire", False, False), ("tests", True, True)],
        )
        self.assertEqual(
            [(i["target"], i["trait"]) for i in self.found["impls"]],
            [("Store", "Load"), ("Store", ""), ("Pair", "From")],
        )
        self.assertEqual(
            [path for path, _ in self.found["uses"]],
            [
                "std::collections::HashMap",
                "std::collections::hash_map::Entry",
                "crate::model",
                "crate::model::Order",
                "crate::model::*",
                "super::errors",
                "super::*",
            ],
        )
        self.assertEqual(self.found["macros"], [("make_getter", 78)])

    def test_crate_attributes_and_unsafe_blocks(self):
        self.assertEqual(self.found["crate_attrs"], ["forbid(unsafe_code)", "warn(missing_docs)"])
        # an unsafe function is not an unsafe block; the second block says why above it
        self.assertEqual(self.found["unsafe_blocks"], [(62, "bare"), (69, "marked")])
        self.assertEqual(self.found["crate_attr_lines"], [2, 3])
        explained = "fn f() {\n    // the pointer was checked above\n    unsafe { go() }\n}\n"
        self.assertEqual(lang_rust.scan(explained)["unsafe_blocks"], [(3, "explained")])

    def test_documentation_spans(self):
        spans = {f["name"]: f["doc_span"] for f in self.found["functions"] if f["doc_span"]}
        self.assertEqual(spans, {"load": (36, 36), "new": (51, 51)})
        between = "#[inline]\n/// Runs.\n/// Twice.\n#[must_use]\npub fn run() {}\n"
        self.assertEqual(lang_rust.scan(between)["functions"][0]["doc_span"], (2, 3))


NAMES_RS = """//! Order store.
use crate::model::Order;
use super::codec::{self, Frame};
use serde::Deserialize;
use self::State::*;

pub const MAX_ROWS: usize = 10;
const defaultLimit: usize = 3;
static retry_count: u32 = 0;

pub struct RowBuffer;
struct row_cache;
#[repr(C)]
pub struct ffi_header { len: u32 }
pub enum State { Idle }

extern "C" {
    fn ZSTD_compress(dst: *mut u8) -> usize;
}

#[no_mangle]
pub extern "C" fn storeOpen(pathPtr: *const u8) -> i32 { 0 }

/// Loads the records.
pub fn load_records(file_name: &str, maxRows: usize) -> Vec<Order> {
    let row_count = 0;
    let mut firstRow = None;
    let Some(head) = firstRow else { return vec![] };
    let (left_half, rightHalf) = (1, 2);
    for next_row in 0..row_count {}
    vec![]
}

pub fn saveAll() {}
fn close() {}

#[cfg(test)]
mod tests {
    use super::*;

    const fixtureName: &str = "x";

    #[test]
    fn loadsNothing_whenEmpty() {
        let badName = 1;
    }
}
"""


class RustMeasureTest(Tmp):
    def options(self, text, path="src/store.rs"):
        found = {}
        for qid, option, line, anchor in lang_rust.measure(text, path)["answers"]:
            found.setdefault(qid, {})[option] = (line, anchor)
        return found

    def test_names_are_judged_where_the_team_chose_them(self):
        found = self.options(NAMES_RS)
        # storeOpen and ZSTD_compress belong to a C interface, close is one word, and tests are not judged
        self.assertEqual(found["NAM-01"], {"snake_case": (25, "load_records"), "camelCase": (34, "saveAll")})
        self.assertEqual(found["NAM-02"], {"snake_case": (25, "file_name"), "camelCase": (25, "maxRows")})
        # a struct laid out for C keeps its C name
        self.assertEqual(found["NAM-03"], {"PascalCase": (11, "RowBuffer"), "snake_case": (12, "row_cache")})
        self.assertEqual(
            found["NAM-04"],
            {"UPPER_SNAKE": (7, "MAX_ROWS"), "other": (8, "defaultLimit"), "same_as_variables": (9, "retry_count")},
        )

    def test_local_variables_are_read_from_let_and_for(self):
        body = "fn run() {\n    let firstRow = 1;\n    let (a_b, cD) = (1, 2);\n    for nextRow in 0..2 {}\n}\n"
        self.assertEqual(self.options(body)["NAM-02"], {"camelCase": (2, "firstRow"), "snake_case": (3, "a_b")})
        # a pattern names a variant or a constant; it declares no variable of that name
        patterns = "fn run(x: Option<u8>) {\n    let Some(inner) = x else { return };\n    let MaxValue = 3;\n}\n"
        self.assertNotIn("NAM-02", self.options(patterns))

    def test_every_answer_cites_a_line_that_holds_its_anchor(self):
        for text in (NAMES_RS, STORE_RS):
            lines = text.splitlines()
            for qid, option, line, anchor in lang_rust.measure(text, "src/store.rs")["answers"]:
                if line:
                    self.assertIn(anchor, lines[line - 1], (qid, option))

    def test_documentation_is_counted_over_what_users_can_call(self):
        self.assertEqual(self.options(NAMES_RS)["DOC-01"], {"some": (25, "load_records")})
        # the methods of a pub trait are public whether or not they say pub; those of an impl are not
        self.assertEqual(self.options(STORE_RS)["DOC-01"], {"some": (37, "load")})
        private = "trait Load {\n    fn load(&self);\n}\npub(crate) fn helper() {}\n"
        self.assertNotIn("DOC-01", self.options(private))
        self.assertEqual(self.options("pub fn run() {}\n")["DOC-01"], {"none": (0, "")})

    def test_tests_inside_a_source_file_are_reported(self):
        self.assertEqual(self.options(NAMES_RS)["TST-01"], {"in_source_file": (38, "mod tests")})
        self.assertNotIn("TST-01", self.options("pub fn run() {}\n"))
        # a file that is itself a test file is placed by where it lies, not by a module inside it
        self.assertNotIn("TST-01", self.options(NAMES_RS, "tests/store.rs"))

    def test_function_lengths_symbols_and_imports(self):
        measured = lang_rust.measure(NAMES_RS, "src/store.rs")
        self.assertEqual(measured["function_lines"], [1, 8, 1, 1, 3])
        # a path into the crate is cut to its module; one that stays in the file, or in test code, is left out
        self.assertEqual(measured["imports"], ["crate::model", "serde", "super::codec"])
        symbols = lang_rust.measure(STORE_RS, "src/store.rs")["symbols"]
        self.assertEqual(symbols[:3], ["mod wire", "pub trait Load", "pub struct Store"])
        self.assertIn("impl Load for Store", symbols)
        self.assertIn("fn Store::new(name, _)", symbols)
        self.assertNotIn("fn loads_an_order()", symbols)

    def test_a_use_inside_an_inline_module_is_read_from_the_file(self):
        inner = "    use super::wire::Frame;\n    use super::super::codec;\n    use self::x;\n"
        text = "mod wire;\nmod inner {\n" + inner + "}\n"
        self.assertEqual(lang_rust.measure(text, "src/a.rs")["imports"], ["self::wire", "super::codec"])

    def test_a_file_whose_brackets_do_not_pair_is_not_measured(self):
        self.assertIsNone(lang_rust.measure("fn run() {\n    let x = (1;\n", "src/a.rs"))

    def test_a_rust_repo_is_measured_by_script_and_the_language_settles_what_it_settles(self):
        files = {"src/store.rs": NAMES_RS, "src/lib.rs": STORE_RS, "tests/api.rs": "fn helper() {}\n"}
        config = self.write_repo(files)
        self.assertEqual(main(["--config", config, "run-all", "--no-checkpoints"]), 0)
        work = self.tmp / "stdx-work"
        script = [a for a in read_jsonl(work / "metrics" / "a.answers.jsonl") if a["lang"] == "rust"]
        self.assertLessEqual({"NAM-01", "NAM-02", "NAM-03", "NAM-04", "DOC-01"}, {a["qid"] for a in script})
        placed = {(a["path"], a["option"]) for a in script if a["qid"] == "TST-01"}
        self.assertEqual(
            placed,
            {("src/store.rs", "in_source_file"), ("src/lib.rs", "in_source_file"), ("tests/api.rs", "separate_tree")},
        )
        calls = [call for call in read_jsonl(work / "plan" / "calls.jsonl") if call["lang"] == "rust"]
        asked = {qid for call in calls for qid in call["qids"]}
        self.assertFalse(asked & {"NAM-01", "NAM-02", "NAM-03", "NAM-04", "DOC-01", "TST-01"})
        self.assertFalse(asked & {"TYP-01", "TYP-05", "NAM-08", "DEP-03", "STR-02", "ERR-09"})
        self.assertTrue(asked)  # the questions that need reading are still put to the model
        standard = (work / "out" / "CODING_STANDARD.md").read_text()
        self.assertIn("| rust | STR-02 How deep is inheritance? | Rust has no inheritance", standard)
        metrics = json.loads((work / "metrics" / "a.json").read_text())["languages"]["rust"]
        self.assertEqual(metrics["unparsed"], 0)
        self.assertGreater(metrics["function_lines_median"], 0)


def rust_file_with_functions(count, inside=""):
    """Return a Rust file with a header and count documented functions of ten lines each.

    inside, such as 'impl Store', puts the functions into one block of that kind.
    """
    header = "//! Steps.\n#![warn(missing_docs)]\n\nuse std::env;\nuse crate::model::{\n    Order,\n};\nmod wire;\n"
    pad = "    " if inside else ""
    body = "".join(
        f"\n{pad}/// step_{i:02d} explains itself.\n{pad}#[inline]\n{pad}pub fn step_{i:02d}(n: usize) -> usize {{\n"
        + f"{pad}    let n = n + env::args().count(); // {{\n" * 6
        + f"{pad}    n\n{pad}}}\n"
        for i in range(count)
    )
    return header + (f"\n{inside} {{{body}}}\n" if inside else body)


class RustChunkTest(Tmp):
    def test_a_large_file_is_cut_at_items_and_keeps_its_header(self):
        text = rust_file_with_functions(12)
        lines = text.splitlines()
        header_end, spans = lang_rust.chunk(text, 150)
        self.assertEqual(lines[header_end - 1], "mod wire;")  # crate attributes, uses and external modules
        self.assertGreater(len(spans), 3)
        self.assertEqual(spans[0][0], header_end + 1)
        self.assertEqual(spans[-1][1], len(lines))
        for (_, last), (first, _) in zip(spans, spans[1:]):
            self.assertEqual(first, last + 1)  # nothing is left out and nothing is shown twice
            self.assertRegex(lines[first - 1], r"^/// step_\d\d explains itself\.$")

    def test_an_impl_larger_than_a_chunk_is_cut_at_its_methods(self):
        for block in ("impl Store", "pub trait Steps", "mod steps"):
            with self.subTest(block=block):
                text = rust_file_with_functions(12, block)
                lines = text.splitlines()
                _, spans = lang_rust.chunk(text, 150)
                self.assertGreater(len(spans), 3)
                for first, _ in spans[2:]:
                    self.assertRegex(lines[first - 1], r"^    /// step_\d\d explains itself\.$")

    def test_an_impl_that_fits_is_not_cut(self):
        second = rust_file_with_functions(3, "impl Other")
        text = rust_file_with_functions(3, "impl Store") + second[second.index("\nimpl Other") :]
        lines = text.splitlines()
        _, spans = lang_rust.chunk(text, 500)  # either impl fits a chunk; the two together do not
        self.assertEqual([lines[first - 1] for first, _ in spans[1:]], ["impl Other {"])

    def test_the_header_ends_at_the_first_item_that_is_not_a_use(self):
        text = "use a::b;\nextern crate alloc;\n\nconst N: usize = 1;\nuse c::d;\nfn run() {}\n"
        self.assertEqual(lang_rust.scan(text)["header_end"], 2)
        self.assertEqual(lang_rust.scan("fn run() {}\nuse a::b;\n")["header_end"], 0)

    def test_one_function_larger_than_a_chunk_is_cut_by_lines(self):
        text = "use a::b;\n\nfn huge() {\n" + "    println!();\n" * 400 + "}\n"
        header_end, spans = lang_rust.chunk(text, 200)
        self.assertEqual(header_end, 1)
        self.assertGreater(len(spans), 2)
        self.assertEqual((spans[0][0], spans[-1][1]), (2, len(text.splitlines())))

    def test_the_pipeline_shows_later_chunks_with_the_header_and_answers_still_resolve(self):
        files = {"src/big.rs": rust_file_with_functions(40, "impl Store")}
        config = self.write_repo(files, "[call]\nmax_unit_tokens = 300\n")
        self.assertEqual(main(["--config", config, "run-all", "--no-checkpoints"]), 0)
        work = self.tmp / "stdx-work"
        units = [u for u in read_jsonl(work / "plan" / "units.jsonl") if u["path"] == "src/big.rs"]
        self.assertGreater(len(units), 1)
        later = [u for u in units if u["start"] > 9]
        self.assertTrue(later and all(u["header_end"] == 8 for u in later))
        self.assertEqual(read_jsonl(work / "obs" / "rejects.jsonl"), [])


INNER_TESTS_RS = """use std::fmt;

/// Adds.
pub fn add(a: u32, b: u32) -> u32 {
    a + b
}

// Tests for add.
#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn adds() {
        assert_eq!(add(1, 2), 3);
    }
}
"""


class RustInnerTestsTest(Tmp):
    def test_a_test_module_at_the_top_of_a_file_is_found_with_its_comment(self):
        self.assertEqual(lang_rust.test_spans(INNER_TESTS_RS), [(8, 17)])
        # a lone test function stays with the code around it, and so does a test module inside another module
        self.assertEqual(lang_rust.test_spans("fn a() {}\n\n#[test]\nfn checks() {}\n"), [])
        nested = "mod outer {\n    #[cfg(test)]\n    mod tests {\n        #[test]\n        fn t() {}\n    }\n}\n"
        self.assertEqual(lang_rust.test_spans(nested), [])

    def test_a_test_module_never_shares_a_chunk_with_other_code(self):
        self.assertEqual(lang_rust.chunk(INNER_TESTS_RS, 10_000), (1, [(2, 7), (8, 17)]))
        after = INNER_TESTS_RS + "\npub fn later() {}\n"
        self.assertEqual(lang_rust.chunk(after, 10_000), (1, [(2, 7), (8, 18), (19, 19)]))

    def test_the_test_questions_are_asked_of_a_test_module_inside_a_source_file(self):
        files = {"src/add.rs": INNER_TESTS_RS, "src/plain.rs": "pub fn run() -> u32 {\n    1\n}\n"}
        config = self.write_repo(files)
        self.assertEqual(main(["--config", config, "run-all", "--no-checkpoints"]), 0)
        work = self.tmp / "stdx-work"
        units = {(u["path"], u["start"], u["end"]): u for u in read_jsonl(work / "plan" / "units.jsonl")}
        self.assertEqual(units[("src/add.rs", 2, 7)]["role"], "src")
        self.assertEqual(units[("src/add.rs", 8, 17)]["role"], "test")
        self.assertEqual(units[("src/add.rs", 8, 17)]["header_end"], 1)  # the file's use lines are shown above it
        self.assertEqual(units[("src/plain.rs", 1, 3)]["role"], "src")  # a file without tests is one unit, as before
        test_unit = units[("src/add.rs", 8, 17)]["unit_id"]
        calls = read_jsonl(work / "plan" / "calls.jsonl")
        about_tests = [call for call in calls if "TST-02" in call["qids"]]
        self.assertTrue(about_tests)
        self.assertTrue(all(call["units"] == [test_unit] for call in about_tests))
        about_source = [call for call in calls if "STR-01" in call["qids"]]
        self.assertTrue(about_source and all(test_unit not in call["units"] for call in about_source))
        answers = [a for a in read_jsonl(work / "obs" / "answers.jsonl") if a["unit_id"] == test_unit]
        self.assertTrue(answers and all(a["role"] == "test" and a["path"] == "src/add.rs" for a in answers))
        self.assertEqual(read_jsonl(work / "obs" / "rejects.jsonl"), [])


class RustGraphTest(Tmp):
    FILES = {
        "Cargo.toml": '[workspace]\nmembers = ["shop", "shop-store"]\n',
        "shop/Cargo.toml": '[package]\nname = "shop"\n',
        "shop/src/main.rs": "mod api;\nuse shop_store::Store;\nfn main() {}\n",
        "shop/src/api/mod.rs": "mod routes;\nuse crate::api::routes::Route;\nuse shop_store::codec::Frame;\n",
        "shop/src/api/routes.rs": "use super::super::main_helpers;\nuse super::Api;\nfn f() { crate::api::g(); }\n",
        "shop-store/Cargo.toml": '[package]\nname = "shop-store"\n',
        "shop-store/build.rs": "fn main() {}\n",
        "shop-store/src/lib.rs": "pub mod codec;\nmod error;\npub use self::error::Error;\n",
        "shop-store/src/codec.rs": "use crate::Error;\nuse std::io::Read;\nuse serde::de::Visitor;\n",
        "shop-store/src/error.rs": "use crate::codec::Frame;\n",
        "shop-store/tests/api.rs": "mod common;\nuse shop_store::codec::Frame;\nuse crate::common::fixture;\n",
        "shop-store/tests/common/mod.rs": "pub fn fixture() {}\n",
        "shop-store/src/tests/deep.rs": "use crate::codec;\n",
    }

    def graph(self):
        self.write_repo(self.FILES)
        imports = {
            path: lang_rust.measure(text, path)["imports"] for path, text in self.FILES.items() if path.endswith(".rs")
        }
        return imports, lang_rust.repo_graph(self.tmp / "repo", imports)

    def test_a_file_reports_the_modules_it_uses(self):
        imports, _ = self.graph()
        # the standard crates are cut to their name; other paths are kept down to the module
        self.assertEqual(imports["shop-store/src/codec.rs"], ["crate", "serde::de", "std"])
        self.assertEqual(imports["shop/src/api/routes.rs"], ["crate::api::g", "super", "super::super::main_helpers"])
        self.assertEqual(imports["shop-store/src/lib.rs"], ["self::error"])

    def test_paths_are_followed_to_the_file_of_the_longest_module(self):
        _, (edges, cycles) = self.graph()
        self.assertEqual(
            {path: sorted(targets) for path, targets in edges.items() if targets},
            {
                "shop/src/main.rs": ["shop-store/src/lib.rs"],
                "shop/src/api/mod.rs": ["shop-store/src/codec.rs", "shop/src/api/routes.rs"],
                # super::super from api::routes is the crate root; crate::api::g is a function of api
                "shop/src/api/routes.rs": ["shop/src/api/mod.rs", "shop/src/main.rs"],
                "shop-store/src/lib.rs": ["shop-store/src/error.rs"],
                "shop-store/src/codec.rs": ["shop-store/src/lib.rs"],
                "shop-store/src/error.rs": ["shop-store/src/codec.rs"],
                # a file in tests/ is a crate of its own: crate:: is that file, and the library is named
                "shop-store/tests/api.rs": ["shop-store/src/codec.rs", "shop-store/tests/common/mod.rs"],
                # a tests directory inside src is a module of the library
                "shop-store/src/tests/deep.rs": ["shop-store/src/codec.rs"],
            },
        )
        self.assertEqual(
            cycles,
            [
                ["shop-store/src/codec.rs", "shop-store/src/error.rs", "shop-store/src/lib.rs"],
                ["shop/src/api/mod.rs", "shop/src/api/routes.rs"],
            ],
        )

    def test_module_places(self):
        places = lang_rust.module_trees(sorted(self.FILES))
        self.assertEqual(places["shop/src/api/routes.rs"], ("shop/src", ("api", "routes")))
        self.assertEqual(places["shop/src/api/mod.rs"], ("shop/src", ("api",)))
        self.assertEqual(places["shop-store/src/lib.rs"], ("shop-store/src", ()))
        self.assertEqual(places["shop-store/tests/api.rs"], ("shop-store/tests", ()))
        self.assertEqual(places["shop-store/tests/common/mod.rs"], ("shop-store/tests", ("common",)))
        self.assertEqual(places["shop-store/src/tests/deep.rs"], ("shop-store/src", ("tests", "deep")))
        self.assertEqual(lang_rust.module_trees(["src/bin/tool.rs", "src/lib.rs"])["src/bin/tool.rs"], ("src/bin", ()))

    def test_crate_names_come_from_the_manifest_beside_the_library(self):
        self.write_repo(self.FILES)
        names = lang_rust.crate_names(self.tmp / "repo", sorted(self.FILES))
        self.assertEqual(names, {"shop_store": "shop-store/src"})  # shop has no lib.rs: nothing can name it

    def test_the_outline_and_the_metrics_carry_the_graph(self):
        config = self.write_repo(self.FILES)
        self.assertEqual(main(["--config", config, "inventory"]), 0)
        self.assertEqual(main(["--config", config, "measure"]), 0)
        work = self.tmp / "stdx-work"
        graph = json.loads((work / "metrics" / "a.json").read_text())["import_graphs"]["rust"]
        self.assertEqual((graph["unit"], graph["modules"], graph["edges"]), ("files", 10, 11))
        self.assertEqual(len(graph["cycles"]), 2)
        outline = (work / "plan" / "outline" / "a.txt").read_text()
        self.assertIn("RUST IMPORT GRAPH: 10 files, 11 internal imports, 2 import cycles", outline)
        self.assertIn("most imported: shop-store/src/codec.rs (by 4 files)", outline)


class CargoTest(Tmp):
    WORKSPACE = (
        '[workspace]\nmembers = ["app"]\n\n[workspace.dependencies]\n'
        'serde = { version = "1.0", features = ["derive"] }\ntokio = "1"\nlibc = "=0.2.155"\n'
    )
    MEMBER = (
        '[package]\nname = "app"\n\n[features]\nrand = ["dep:rand"]\n\n[dependencies]\n'
        'serde.workspace = true\ntokio = { workspace = true }\nstore = { path = "../store" }\nrand = "*"\n'
        'fork = { git = "https://example.com/fork" }\npinned = { git = "https://example.com/p", rev = "abc123" }\n\n'
        "[target.'cfg(unix)'.dependencies]\nnix = \"=0.29.0\"\n\n[dev-dependencies.tempfile]\nversion = \"3\"\n"
    )

    def pinning(self, paths):
        """Return the DEP-05 answers for the repo whose Rust files are paths."""
        return [a for a in lang_rust.repo_answers(self.tmp / "repo", paths) if a[1] == "DEP-05"]

    def test_how_one_dependency_is_pinned(self):
        self.assertEqual(cargo.pinning("1.2"), "range")  # cargo reads a bare version as ^1.2
        self.assertEqual(cargo.pinning({"version": "~1.2", "features": ["x"]}), "range")
        self.assertEqual(cargo.pinning(">=1, <2"), "range")
        self.assertEqual(cargo.pinning("=1.2.3"), "exact")
        self.assertEqual(cargo.pinning({"git": "https://example.com/p", "tag": "v1"}), "exact")
        self.assertEqual(cargo.pinning("*"), "unpinned")
        self.assertEqual(cargo.pinning({"git": "https://example.com/p", "branch": "main"}), "unpinned")
        # these name no version of their own
        self.assertIsNone(cargo.pinning({"workspace": True}))
        self.assertIsNone(cargo.pinning({"path": "../store"}))

    def test_each_manifest_reports_how_its_own_dependencies_are_pinned(self):
        files = {"Cargo.toml": self.WORKSPACE, "app/Cargo.toml": self.MEMBER, "app/src/main.rs": "fn main() {}\n"}
        self.write_repo(files)
        answers = self.pinning(["app/src/main.rs"])
        self.assertEqual(
            sorted(answers),
            [
                ("Cargo.toml", "DEP-05", "exact", 7, "libc"),
                ("Cargo.toml", "DEP-05", "range", 5, "serde"),
                # the member's serde, tokio and store are not its own to pin; rand the feature is not rand the crate
                ("app/Cargo.toml", "DEP-05", "exact", 13, "pinned"),
                ("app/Cargo.toml", "DEP-05", "range", 18, "tempfile"),
                ("app/Cargo.toml", "DEP-05", "unpinned", 11, "rand"),
            ],
        )
        for path, _, _, line, anchor in answers:
            self.assertIn(anchor, (self.tmp / "repo" / path).read_text().splitlines()[line - 1])

    def test_the_dominant_way_is_reported_alone(self):
        many = "[dependencies]\n" + "".join(f'crate{i} = "1.{i}"\n' for i in range(19)) + 'odd = "=2.0.0"\n'
        self.write_repo({"Cargo.toml": many, "src/lib.rs": "pub fn run() {}\n"})
        self.assertEqual(self.pinning(["src/lib.rs"]), [("Cargo.toml", "DEP-05", "range", 2, "crate0")])

    def test_a_manifest_that_is_not_toml_is_left_out(self):
        self.write_repo({"Cargo.toml": "[dependencies\nserde = 1\n", "src/lib.rs": "pub fn run() {}\n"})
        self.assertEqual(self.pinning(["src/lib.rs"]), [])
        self.assertFalse([a for a in lang_rust.repo_answers(self.tmp / "repo", ["src/lib.rs"]) if "Cargo" in a[0]])

    def test_pinning_is_read_from_the_manifest_and_not_asked_of_the_model(self):
        files = {"Cargo.toml": '[package]\nname = "a"\n\n[dependencies]\nserde = "1"\n', "src/lib.rs": STORE_RS}
        config = self.write_repo(files)
        self.assertEqual(main(["--config", config, "run-all", "--no-checkpoints"]), 0)
        work = self.tmp / "stdx-work"
        pinned = [a for a in read_jsonl(work / "metrics" / "a.answers.jsonl") if a["qid"] == "DEP-05"]
        found = [(a["path"], a["lang"], a["option"], a["line"]) for a in pinned]
        self.assertEqual(found, [("Cargo.toml", "rust", "range", 5)])
        self.assertFalse([call for call in read_jsonl(work / "plan" / "calls.jsonl") if "DEP-05" in call["qids"]])
        entry = json.loads((work / "tallies" / "tallies.json").read_text())["languages"]["rust"]["DEP-05"]
        self.assertEqual((entry["standing"], entry["winner"]), ("consensus", "range"))


IDIOMS_RS = """//! Orders: loading and saving.
use std::fmt::{self, Debug, Display};
use std::io::Read;
use std::io::Write;
#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;
use std::str::FromStr;
use std::sync::atomic::AtomicUsize;
use std::sync::OnceLock;

use crate::model::Order;
use super::wire;
use self::Kind::*;
pub use crate::model::Row;

mod log;

// ---------- state ----------

static LOADED: AtomicUsize = AtomicUsize::new(0);
static NAMES: OnceLock<Vec<&'static str>> = OnceLock::new();

/// What went wrong.
#[derive(Debug, thiserror::Error)]
pub enum LoadError {
    #[error("missing")]
    Missing,
}

#[derive(Debug)]
pub struct ParseError;

impl std::error::Error for ParseError {}

impl Display for ParseError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("parse error")
    }
}

pub enum Kind {
    Fast,
    Slow,
}

pub struct Own<T> {
    pub is_open: bool,
    pub cached: bool,
    value: T,
}

impl FromStr for Kind {
    type Err = ParseError;
    fn from_str(text: &str) -> Result<Self, Self::Err> {
        Ok(Fast)
    }
}

impl<T> Own<T> {
    /// Opens a store.
    ///
    /// # Errors
    ///
    /// Fails when the order is missing.
    ///
    /// ```
    /// let own = Own::open(1, true)?;
    /// ```
    pub fn open(count: u32, verbose: bool) -> Result<Self, LoadError> {
        let wide = count as u64;
        let small = u8::try_from(count).expect("count fits in a byte");
        let name = "orders".to_string();
        let other = String::from("rows");
        let mark = 'x'.to_string();
        let note = "call x.unwrap() or panic!() here";
        log::write(&name);
        todo!()
    }

    /// Reads one order.
    pub fn read(&self, source: &mut dyn Read) -> std::io::Result<Order> {
        let token = self.parser.expect("(")?;
        // TODO(alex): stop calling unwrap()
        let first = source.bytes().next().unwrap();
        tracing::debug!("read one");
        unreachable!()
    }

    pub fn cast<U>(self) -> Own<U> {
        unimplemented!()
    }

    fn all<E>(self) -> Result<Vec<T>, E> {
        debug_assert!(self.is_open);
        Ok(Vec::new())
    }

    fn describe(&self) -> Result<String, Box<dyn std::error::Error>> {
        Ok(String::new())
    }

    fn parse(&self) -> anyhow::Result<Kind> {
        Ok(Slow)
    }

    fn wire(&self) -> Result<(), serde_json::Error> {
        Ok(())
    }

    fn text(&self) -> Result<(), String> {
        Ok(())
    }
}

impl Kind {
    pub fn fastest() -> Kind {
        Fast
    }

    /// # Safety
    ///
    /// The pointer must be valid.
    pub unsafe fn from_raw(raw: *const u8) -> Self {
        // SAFETY: the caller promises a valid pointer.
        let byte = unsafe { *raw };
        let again = unsafe { *raw };
        Slow
    }

    pub unsafe fn unchecked() -> Self {
        Slow
    }

    fn peek(raw: *const u8) -> u8 {
        let wide = 0;

        unsafe { *raw }
    }
}

/// A doc comment is not a reason.
#[allow(dead_code)]
fn unused() {}

#[allow(clippy::too_many_lines)] // generated from the wire schema
fn long() {}

#[expect(unused_variables, reason = "kept for the next release")]
fn later() {
    std::thread::spawn(|| {});
}

extern "C" {
    fn puts(text: *const u8) -> i32;
}

pub async fn fetch() -> Result<(), LoadError> {
    wire::get().await
}

#[cfg(test)]
mod tests {
    use super::*;
    use rstest::rstest;

    #[test]
    fn test_opens() {
        let own = Own::<u8>::open(1, true).unwrap();
        assert!(own.is_open);
    }

    #[test]
    fn reads_every_kind() -> Result<(), LoadError> {
        for kind in [Fast, Slow] {
            assert_eq!(kind as u8, 0);
        }
        Ok(())
    }

    #[rstest]
    #[case(1)]
    fn casts(#[case] count: u32) {
        panic!("not yet");
    }

    fn helper() {}
}
"""
IDIOMS_TEST_RS = """use orders::Own;
use proptest::prelude::*;

#[test]
fn opens() {
    let own = Own::<u8>::open(1, true).expect("opens");
    assert!(own.is_open);
}

#[tokio::test]
async fn test_fetches() -> anyhow::Result<()> {
    orders::fetch().await?;
    Ok(())
}

fn fixture() -> Own<u8> {
    Own::open(1, false).unwrap()
}
"""
CRATES = {
    "Cargo.toml": (
        '[workspace]\nmembers = ["core", "cli"]\n\n[workspace.package]\nedition = "2021"\n\n'
        '[workspace.lints.rust]\nunsafe_code = "forbid"\n\n'
        '[workspace.lints.clippy]\npedantic = { level = "warn", priority = -1 }\n'
    ),
    "Cargo.lock": "version = 3\n",
    "core/Cargo.toml": (
        '[package]\nname = "core"\nedition.workspace = true\nrust-version = "1.74"\n\n[lints]\nworkspace = true\n'
    ),
    "core/src/lib.rs": "#![warn(missing_docs)]\npub mod store;\n",
    "core/src/store.rs": "pub mod disk;\n",
    "core/src/store/disk.rs": "pub fn flush() {}\n",
    "cli/Cargo.toml": '[package]\nname = "cli"\nedition = "2018"\n',
    "cli/src/main.rs": "#![deny(\n    unsafe_code,\n    clippy::all\n)]\nmod net;\nfn main() {}\n",
    "cli/src/net/mod.rs": "pub fn dial() {}\n",
    "cli/tests/common/mod.rs": "pub fn setup() {}\n",
    "fuzz/Cargo.toml": '[package]\nname = "fuzz"\n',
    "fuzz/src/main.rs": "fn main() {}\n",
}


class RustPackTest(Tmp):
    def options(self, text, path):
        found = {}
        for qid, option, line, anchor in lang_rust.measure(text, path)["answers"]:
            found.setdefault(qid, {})[option] = (line, anchor)
        return found

    def crate_answers(self, files):
        """Write files as a repo and return {(path, question id): (option, line, anchor)} for its crates."""
        self.write_repo(files)
        answers = lang_rust.repo_answers(self.tmp / "repo", sorted(name for name in files if name.endswith(".rs")))
        for path, qid, _, line, anchor in answers:
            if line:
                self.assertIn(anchor, files[path].splitlines()[line - 1], (path, qid))
        return {(path, qid): (option, line, anchor) for path, qid, option, line, anchor in answers}

    def test_how_failure_is_handled_is_read_from_the_code_that_is_not_a_test(self):
        found = self.options(IDIOMS_RS, "src/orders.rs")
        # a parser's own expect("(")? is not Option::expect, and the unwrap in the test module is not counted
        self.assertEqual(found["RS-01"], {"expect": (71, "expect"), "unwrap": (84, "unwrap")})
        # panic!() in a string and in a test are not calls in the code
        self.assertEqual(found["RS-02"], {"todo_or_unimplemented": (77, "todo!"), "unreachable": (86, "unreachable!")})
        self.assertEqual(found["ERR-08"], {"used": (94, "debug_assert!")})
        self.assertEqual(
            found["RS-03"],
            {
                "own_error_type": (69, "open"),
                "std_error": (81, "read"),
                "boxed_dyn_error": (98, "describe"),
                "anyhow_or_eyre": (102, "parse"),
                "library_error": (106, "wire"),
                "string_or_unit": (110, "text"),
            },
        )
        self.assertEqual(found["RS-04"], {"derive_macro": (25, "LoadError"), "manual_impl": (33, "ParseError")})
        self.assertEqual(found["RS-05"], {"tracing": (85, "tracing")})  # log:: is this file's own module

    def test_an_error_type_the_function_did_not_choose_is_not_counted(self):
        imported, local = {"io": "std::io", "Error": "serde::de::Error"}, {"wire", "LoadError"}
        kinds = {
            "Result<Self,Self::Err>": None,  # FromStr chose it
            "Result<T,E>": None,
            "Result<S::Ok,S::Error>": None,
            "fmt::Result": None,
            "Result<Hir,Vec<Hir>>": None,  # the input handed back, not an error
            "Result<E,Self>": None,
            "Option<u8>": None,
            "io::Result<()>": "std_error",
            "Result<(),io::Error>": "std_error",
            "Result<(),Error>": "library_error",  # the use says where Error comes from
            "Result<(),wire::Error>": "own_error_type",
            "Result<(),Box<LoadError>>": "own_error_type",
            "crate::Result<()>": "own_error_type",
            "Result<u8>": "own_error_type",  # an alias a glob brought in
            "Result<(),&'staticstr>": "string_or_unit",
            "Result<(),Box<dynError+Send+Sync>>": "boxed_dyn_error",
            "eyre::Result<()>": "anyhow_or_eyre",
        }
        for returns, kind in kinds.items():
            self.assertEqual(pack_rust.error_kind(returns, imported, local), kind, returns)

    def test_unsafe_code_and_its_explanations(self):
        found = self.options(IDIOMS_RS, "src/orders.rs")
        self.assertEqual(found["RS-06"], {"unsafe_code": (123, "from_raw"), "ffi": (154, "puts")})
        self.assertEqual(found["DOC-10"], {"marked": (125, "unsafe"), "not_explained": (137, "unsafe")})
        self.assertEqual(found["RS-08"], {"safety_section": (123, "from_raw"), "no_safety_section": (130, "unchecked")})
        # a documentation comment above #[allow] describes the item; a comment after it, or reason = "...", explains it
        self.assertEqual(found["SEC-06"], {"with_reason": (125, "unsafe"), "without_reason": (137, "unsafe")})
        text = "/// Adds.\n#[allow(dead_code)]\nfn add() {}\n"
        self.assertEqual(self.options(text, "src/a.rs")["SEC-06"], {"without_reason": (2, "#[allow(")})
        for reasoned in (
            "#[allow(dead_code)] // used by the macro below\nfn add() {}\n",
            "// used by the macro below\n#[allow(dead_code)]\nfn add() {}\n",
            '#[expect(dead_code, reason = "used by the macro below")]\nfn add() {}\n',
            "#![allow(\n    // the generated code trips this\n    clippy::all,\n)]\nfn add() {}\n",
        ):
            self.assertEqual(set(self.options(reasoned, "src/a.rs")["SEC-06"]), {"with_reason"}, reasoned)

    def test_documentation_sections_and_types(self):
        found = self.options(IDIOMS_RS, "src/orders.rs")
        self.assertEqual(found["RS-09"], {"errors_section": (69, "open"), "no_errors_section": (81, "read")})
        self.assertEqual(found["RS-10"], {"some": (69, "open")})
        # Own<U> returned from a method of Own<T> is another type: Self could not have named it
        self.assertEqual(found["RS-14"], {"self_keyword": (54, "from_str"), "type_name": (116, "fastest")})
        self.assertEqual(found["RS-15"], {"some": (25, "LoadError")})
        self.assertEqual(found["RS-16"], {"as_cast": (70, "u64"), "from_or_try_from": (71, "u8")})
        # 'x'.to_string() turns a character into a String, which is another matter
        self.assertEqual(found["RS-17"], {"to_string": (72, "to_string"), "string_from": (73, "String")})
        self.assertEqual(found["NAM-07"], {"prefixed": (47, "is_open"), "not_prefixed": (48, "cached")})

    def test_imports_globals_and_concurrency(self):
        found = self.options(IDIOMS_RS, "src/orders.rs")
        self.assertEqual(found["DEP-01"], {"absolute": (11, "use"), "relative": (12, "use"), "wildcard": (13, "use")})
        # the use under #[cfg(unix)] could not have been merged, and a re-export is not an import
        self.assertEqual(found["RS-19"], {"nested_braces": (2, "use"), "one_use_per_item": (4, "use")})
        # an atomic can change; a OnceLock is filled in once, and &'static str is not a static
        self.assertEqual(found["TYP-02"], {"present": (20, "LOADED")})
        self.assertEqual(found["TYP-10"], {"threads": (150, "thread::spawn"), "async_await": (157, "fetch")})
        self.assertEqual(found["DOC-07"], {"with_owner_or_ticket": (83, "TODO(alex): stop calling unwrap()")})
        self.assertEqual(found["DOC-09"], {"used": (18, "// ---------- state ----------")})

    def test_tests_inside_a_source_file_answer_the_questions_about_tests(self):
        found = self.options(IDIOMS_RS, "src/orders.rs")
        self.assertEqual(found["RS-23"], {"test_prefix": (167, "test_opens"), "no_prefix": (173, "reads_every_kind")})
        self.assertEqual(
            found["RS-24"], {"unwrap_or_expect": (167, "test_opens"), "returns_result": (173, "reads_every_kind")}
        )
        self.assertEqual(found["RS-25"], {"rstest_or_test_case": (164, "rstest")})
        self.assertEqual(found["TST-06"], {"used": (173, "reads_every_kind")})  # a loop with an assertion in it

    def test_a_test_file_answers_the_questions_about_tests_and_not_those_about_production_code(self):
        found = self.options(IDIOMS_TEST_RS, "tests/orders.rs")
        self.assertEqual(found["RS-23"], {"no_prefix": (5, "opens"), "test_prefix": (11, "test_fetches")})
        self.assertEqual(found["RS-24"], {"unwrap_or_expect": (5, "opens"), "returns_result": (11, "test_fetches")})
        self.assertEqual(found["RS-25"], {"proptest_or_quickcheck": (2, "proptest")})
        self.assertEqual(found["RS-18"], {"tokio": (10, "tokio")})
        self.assertEqual(found["TST-06"], {"not_used": (0, "")})
        self.assertFalse({"RS-01", "RS-02", "RS-03", "RS-06", "ERR-08", "TYP-02", "TYP-10", "DEP-01"} & set(found))
        plain = self.options("#[test]\nfn adds() {\n    assert_eq!(1 + 1, 2);\n}\n", "tests/add.rs")
        self.assertEqual(plain["RS-25"], {"built_in_only": (0, "")})

    def test_a_file_with_code_and_none_of_it_says_so(self):
        found = self.options("pub fn add(left: u32, right: u32) -> u32 {\n    left + right\n}\n", "src/add.rs")
        absent = {"RS-01": "neither", "RS-02": "none", "RS-06": "neither", "ERR-08": "not_used", "TYP-02": "absent"}
        absent.update({"SEC-06": "no_suppressions", "DOC-07": "none_present", "DOC-09": "not_used"})
        for qid, option in absent.items():
            self.assertEqual(found[qid], {option: (0, "")}, qid)
        self.assertFalse({"RS-03", "RS-05", "RS-16", "RS-17", "RS-19", "RS-23", "TST-06", "TYP-10"} & set(found))
        # a file that only declares things has no code that could have panicked
        declared = self.options("pub mod store;\npub struct Order;\n", "src/lib.rs")
        self.assertFalse({"RS-01", "RS-02", "RS-06", "ERR-08", "TYP-02"} & set(declared))

    def test_every_answer_cites_a_line_that_holds_its_anchor(self):
        for text, path in ((IDIOMS_RS, "src/orders.rs"), (IDIOMS_TEST_RS, "tests/orders.rs")):
            lines = text.splitlines()
            for qid, option, line, anchor in lang_rust.measure(text, path)["answers"]:
                if line:
                    self.assertIn(anchor, lines[line - 1], (qid, option))

    def test_a_crate_sets_its_lints_in_its_root_file_or_in_its_manifest(self):
        found = self.crate_answers(CRATES)
        # core takes the workspace's [lints] table and adds one of its own in lib.rs
        self.assertEqual(found[("Cargo.toml", "RS-07")], ("forbid", 8, "unsafe_code"))
        self.assertEqual(found[("core/src/lib.rs", "RS-11")], ("warn", 1, "missing_docs"))
        self.assertEqual(found[("Cargo.toml", "RS-12")], ("pedantic", 11, "pedantic"))
        # cli sets its own in an attribute that runs over several lines
        self.assertEqual(found[("cli/src/main.rs", "RS-07")], ("deny", 2, "unsafe_code"))
        self.assertEqual(found[("cli/src/main.rs", "RS-11")], ("not_set", 0, ""))
        self.assertEqual(found[("cli/src/main.rs", "RS-12")], ("all", 3, "clippy::all"))

    def test_layout_lock_file_edition_and_minimum_rust_are_read_per_package(self):
        found = self.crate_answers(CRATES)
        layout = {path: answer[0] for (path, qid), answer in found.items() if qid == "RS-13"}
        # tests/common/mod.rs has to be a mod.rs: cargo would build tests/common.rs as a test of its own
        self.assertEqual(layout, {"core/src/store.rs": "named_file", "cli/src/net/mod.rs": "mod_rs"})
        self.assertEqual(found[("Cargo.toml", "RS-20")], ("committed", 0, ""))  # asked where cargo writes the lock
        self.assertEqual(found[("core/Cargo.toml", "RS-21")], ("edition_2021", 3, "edition"))  # from the workspace
        self.assertEqual(found[("cli/Cargo.toml", "RS-21")], ("edition_2018", 3, "edition"))
        self.assertEqual(found[("core/Cargo.toml", "RS-22")], ("declared", 4, "rust-version"))
        self.assertEqual(found[("cli/Cargo.toml", "RS-22")], ("not_declared", 0, ""))
        # the fuzz crate serves the packages beside it and answers nothing
        self.assertFalse([key for key in found if key[0].startswith("fuzz/")])
        self.assertEqual({key[0] for key in found if key[1] == "RS-20"}, {"Cargo.toml"})
        old = self.crate_answers({"Cargo.toml": '[package]\nname = "old"\n', "src/lib.rs": "pub fn run() {}\n"})
        self.assertEqual(old[("Cargo.toml", "RS-21")], ("edition_2015", 0, ""))  # what cargo assumes when none is given

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_a_lock_file_that_git_ignores_is_not_committed(self):
        files = {"Cargo.toml": '[package]\nname = "a"\n', "Cargo.lock": "version = 3\n", ".gitignore": "Cargo.lock\n"}
        self.write_repo({**files, "src/lib.rs": "pub fn run() {}\n"})
        repo = self.tmp / "repo"

        def git(*args):
            identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
            subprocess.run(["git", "-C", str(repo), *identity, *args], check=True, capture_output=True)

        git("init", "-q")
        git("add", ".")
        git("commit", "-q", "-m", "first")
        self.assertEqual(cargo.lock_files(repo), set())
        answers = {qid: option for _, qid, option, _, _ in lang_rust.repo_answers(repo, ["src/lib.rs"])}
        self.assertEqual(answers["RS-20"], "not_committed")
        git("add", "-f", "Cargo.lock")
        self.assertEqual(cargo.lock_files(repo), {"Cargo.lock"})

    def test_the_pack_is_answered_by_script_and_becomes_rules(self):
        files = {
            "Cargo.toml": '[package]\nname = "orders"\nedition = "2021"\n\n[dependencies]\nserde = "1"\n',
            "src/lib.rs": "#![forbid(unsafe_code)]\npub mod orders;\n",
            "src/orders.rs": IDIOMS_RS,
            "tests/orders.rs": IDIOMS_TEST_RS,
            "tools/report.py": "def report(rows):\n    return len(rows)\n",
        }
        config = self.write_repo(files)
        self.assertEqual(main(["--config", config, "run-all", "--no-checkpoints"]), 0)
        work = self.tmp / "stdx-work"
        calls = read_jsonl(work / "plan" / "calls.jsonl")
        units = {unit["unit_id"]: unit for unit in read_jsonl(work / "plan" / "units.jsonl")}
        asked = {lang: set() for lang in ("rust", "python")}
        for call in calls:
            for unit_id in call["units"]:
                if units[unit_id]["lang"] in asked:
                    asked[units[unit_id]["lang"]] |= set(call["qids"])
        self.assertFalse(asked["rust"] & pack_rust.MEASURED)  # no model call for what the script answers
        self.assertFalse({qid for qid in asked["python"] if qid.startswith("RS-")})
        # the questions the pack took over for Rust are still asked of the model about Python
        self.assertTrue({"DOC-10", "ERR-08", "TYP-02", "DEP-01"} <= asked["python"])
        tallies = json.loads((work / "tallies" / "tallies.json").read_text())["languages"]["rust"]
        self.assertEqual((tallies["RS-07"]["standing"], tallies["RS-07"]["winner"]), ("consensus", "forbid"))
        self.assertEqual(tallies["RS-21"]["winner"], "edition_2021")
        self.assertEqual(tallies["RS-23"]["standing"], "split")
        standard = (work / "out" / "CODING_STANDARD.md").read_text()
        for heading in ("#### RS-07", "#### RS-21", "#### RS-05", "#### RS-18"):
            self.assertIn(heading, standard)
        self.assertIn("**RS-01** (rust)", standard)  # a split is listed as an open question, not as a rule


ORDERS_C = """/* Orders: loading and saving. */
#ifndef ORDERS_C
#define ORDERS_C

#include <stdio.h>
#include "orders.h"

#define ORDERS_MAX 64
#define ORDER_OK(order) ((order) != NULL)
#define ORDERS_DEBUG
#define order_alias order_load
#define LOCAL static
#define FORCE_INLINE LOCAL inline __attribute__((always_inline))
#if defined(_WIN32)
#  define EXPORT __declspec(dllexport)
#else
#  define EXPORT extern
#endif

typedef unsigned long order_id;
typedef struct order order_t, *order_ref;
typedef int (*order_visit)(const order_t *order, void *state);

struct order {
    order_id id;
    char name[ORDERS_MAX], *note;
    unsigned paid : 1;
    struct { int x, y; } at;
    int (*compare)(const void *, const void *);
};

typedef enum order_state {
    ORDER_NEW,
    ORDER_PAID = 4,
    ORDER_GONE __attribute__((deprecated)),
} order_state;

typedef union {
    int whole;
    float part;
} amount_t;

static int order_count = 0;
static const char *const names[] = {"new", "paid"};
extern order_t *orders_head;
EXPORT int orders_version;
DEFINE_MUTEX(orders_lock);

int order_save(const struct order *order, FILE *out);

/* Loads an order.
   Returns NULL when there is none. */
static order_t *
order_load(order_id id, const char *path)
{
    order_t *found = NULL, all[4];
    unsigned i, total = 0;
    FILE *in = fopen(path, "r");
    int (*visit)(int) = NULL;

    for (int tries = 0; tries < 3; tries++) {
        struct stat state;
        total += tries * i;
    }
    return found;
}

#ifdef _WIN32
int order_open(HANDLE handle)
#else
int order_open(int handle)
#endif
{
    if (handle) {
        return 1;
    }
    return 0;
}

int order_sum(a, b)
    int a;
    long b;
{
    return a + b;
}

FORCE_INLINE int order_paid(const order_t *order) { return order->paid; }

TEST(orders, load)
{
    int ok = 1;
}

G_DEFINE_TYPE(Order, order, G_TYPE_OBJECT)

// Frees an order.
ORDERS_DEPRECATED("use order_release")
void order_free(struct order *order, int Py_UNUSED(flags));

void (*order_handler(int signal, void (*handler)(int)))(int);

#if 0
int never(void) { return 0; }
#endif

#ifndef NDEBUG
#  error "debug builds only"
int broken(
#endif

#endif
"""

BUILT_NAMES_C = """#include "port/def.inc"

#define FN(X) X##Order
#define PRIVATE(x) x##_internal_only

typedef struct FN(Slot) {
    char *PRIVATE(ptr);
    int size;
} FN(Slot);

enum {
    PRIVATE(kGuardSize) = 32,
    COLOURS(AS_ENUM)
    kPlain
};

extern const PRIVATE(Entry) *PRIVATE(entry_list);
static const MODEL("small") unsigned char kOrder[4] = {1, 2, 3, 4};

API_INLINE double FN(Cost)(const FN(Slot) *slot, int Py_UNUSED(flags)) {
    char *RESTRICT const out = slot->ptr;
    z_const unsigned char FAR *next;
    PRIVATE(Entry) entry;
    BEGIN_ALLOW_THREADS
    order_t *first = out;
    return 0;
}

PRIVATE(Result)
PRIVATE(Read)(const char *ptr);

int class_of(int class, int new, int *template);
"""


class CFamilyScanTest(unittest.TestCase):
    def setUp(self):
        self.found = lang_cfamily.scan(ORDERS_C, "c")
        self.functions = {f["name"]: f for f in self.found["functions"]}

    def lines(self, start):
        """Return the 1-based numbers of the fixture's lines that begin with start."""
        return [number for number, row in enumerate(ORDERS_C.splitlines(), 1) if row.startswith(start)]

    def test_functions_with_their_lines_parameters_and_storage(self):
        load = self.functions["order_load"]
        first = self.lines("static order_t *")[0]
        self.assertEqual((load["line"], load["name_line"], load["end"]), (first, first + 1, first + 13))
        self.assertEqual(load["params"], [("id", "order_id"), ("path", "const char *")])
        self.assertEqual((load["static"], load["inline"], load["returns"]), (True, False, "order_t *"))
        self.assertTrue(load["doc"])  # the block comment that ends on the line above
        self.assertEqual(ORDERS_C[load["body"][0]], "{")
        self.assertEqual(ORDERS_C[load["body"][1] - 1], "}")
        save = self.functions["order_save"]
        self.assertIsNone(save["body"])  # a prototype
        self.assertEqual(save["params"], [("order", "const struct order *"), ("out", "FILE *")])
        self.assertFalse(save["static"] or save["doc"])
        handler = self.functions["order_handler"]  # returns a pointer to a function
        self.assertEqual([name for name, _ in handler["params"]], ["signal", "handler"])
        names = "order_save order_load order_open order_sum order_paid TEST order_free order_handler"
        self.assertEqual(list(self.functions), names.split())

    def test_a_header_written_once_for_each_platform_is_one_function(self):
        opened = self.functions["order_open"]
        first = self.lines("int order_open(HANDLE")[0]
        self.assertEqual((opened["line"], opened["end"]), (first, first + 9))
        self.assertEqual(opened["params"], [("handle", "HANDLE")])
        self.assertEqual(opened["returns"], "int")
        self.assertIn((first + 1, first + 2), self.found["left_out"])  # the #else branch
        self.assertTrue(self.found["balanced"])

    def test_old_style_definitions_and_functions_that_macros_write(self):
        old = self.functions["order_sum"]
        self.assertTrue(old["kr"])
        self.assertEqual([name for name, _ in old["params"]], ["a", "b"])
        self.assertEqual(old["end"] - old["line"], 5)
        test = self.functions["TEST"]
        self.assertTrue(test["macro"])  # TEST(orders, load) { ... } names no function of the file's own
        self.assertEqual(test["locals"], [("ok", test["line"] + 2)])
        self.assertFalse(old["macro"] or self.functions["order_load"]["macro"])

    def test_storage_that_a_macro_of_the_file_stands_for(self):
        paid = self.functions["order_paid"]  # FORCE_INLINE is LOCAL inline, and LOCAL is static
        self.assertTrue(paid["static"] and paid["inline"])
        values = {v["name"]: v for v in self.found["values"]}
        self.assertEqual(list(values), ["order_count", "names", "orders_head", "orders_version"])
        self.assertEqual((values["names"]["static"], values["names"]["const"]), (True, True))
        self.assertTrue(values["orders_head"]["extern"])
        # EXPORT is extern on one platform and not on the other: which one holds is the build's choice
        self.assertFalse(values["orders_version"]["extern"])

    def test_a_macro_call_above_a_declaration_leads_it(self):
        free = self.functions["order_free"]
        macro_line = self.lines("ORDERS_DEPRECATED")[0]
        self.assertEqual((free["lead"], free["line"]), (macro_line, macro_line + 1))
        self.assertTrue(free["doc"])  # the comment stands above the macro
        self.assertEqual(free["params"][1][0], "flags")  # the name inside Py_UNUSED(flags)
        self.assertIn(macro_line, self.found["starts"])
        self.assertNotIn(macro_line + 1, self.found["starts"])
        calls = dict(self.found["macro_calls"])
        self.assertEqual(sorted(calls), ["DEFINE_MUTEX", "G_DEFINE_TYPE", "ORDERS_DEPRECATED"])
        self.assertIn(calls["G_DEFINE_TYPE"], self.found["starts"])  # a declaration of its own

    def test_types_with_their_fields_enumerators_and_typedefs(self):
        order, state, amount = self.found["types"]
        first = self.lines("struct order {")[0]
        self.assertEqual((order["kind"], order["name"]), ("struct", "order"))
        self.assertEqual((order["line"], order["end"]), (first, first + 6))
        self.assertEqual(
            [(name, line - first) for name, _, line in order["fields"]],
            [("id", 1), ("name", 2), ("note", 2), ("paid", 3), ("at", 4), ("compare", 5)],
        )
        self.assertEqual(dict((name, kind) for name, kind, _ in order["fields"])["note"], "char *")
        self.assertEqual((state["kind"], state["name"], state["aliases"]), ("enum", "order_state", ["order_state"]))
        self.assertEqual([name for name, _ in state["enumerators"]], ["ORDER_NEW", "ORDER_PAID", "ORDER_GONE"])
        self.assertEqual((amount["kind"], amount["name"], amount["aliases"]), ("union", "", ["amount_t"]))
        self.assertEqual(
            [(t["name"], t["kind"]) for t in self.found["typedefs"]],
            [
                ("order_id", "other"), ("order_t", "struct"), ("order_ref", "struct"), ("order_visit", "function"),
                ("order_state", "enum"), ("amount_t", "union"),
            ],
        )

    def test_local_variables(self):
        load = self.functions["order_load"]
        body = load["name_line"] + 1
        self.assertEqual(
            [(name, line - body) for name, line in load["locals"]],
            [("found", 1), ("all", 1), ("i", 2), ("total", 2), ("in", 3), ("visit", 4), ("tries", 6), ("state", 7)],
        )  # 'total += tries * i;' declares nothing

    def test_where_each_local_variable_is_declared(self):
        text = (
            "int f(int n) {\n    int a = 0;\n    a = n;\n    int b = a;\n    for (int i = 0; i < n; i++) {\n"
            "        int c = i;\n        a += c;\n        int d = 1;\n    }\n    LOCK_HELD\n    if (n) { int g; }\n"
            "    return a;\n}\nint h(void) {\n    Py_BEGIN_ALLOW_THREADS\n    int k = 0;\n    return k;\n}\n"
        )
        placed = {f["name"]: f["placed"] for f in lang_cfamily.scan(text, "c")["functions"]}
        # a block of its own starts afresh; a macro alone on a line is not a statement
        self.assertEqual(
            placed["f"],
            [
                ("a", 2, "top"), ("b", 4, "after_statement"), ("i", 5, "for"), ("c", 6, "top"),
                ("d", 8, "after_statement"), ("g", 11, "top"),
            ],
        )
        self.assertEqual(placed["h"], [("k", 16, "top")])

    def test_macros_includes_and_the_guard(self):
        kinds = {(m["name"], m["kind"]) for m in self.found["macros"]}
        self.assertLessEqual(
            {
                ("ORDERS_MAX", "constant"), ("ORDER_OK", "function"), ("ORDERS_DEBUG", "flag"),
                ("order_alias", "alias"), ("FORCE_INLINE", "code"),
            },
            kinds,
        )
        self.assertEqual(
            [(i["path"], i["system"], i["line"]) for i in self.found["includes"]],
            [("stdio.h", True, 5), ("orders.h", False, 6)],
        )
        self.assertEqual(self.found["guard"], "ifndef")
        self.assertEqual(lang_cfamily.scan("#pragma once\nint order_count(void);\n")["guard"], "pragma_once")
        self.assertEqual(lang_cfamily.scan("int order_count(void);\n")["guard"], "")

    def test_branches_no_build_reads_are_left_out(self):
        names = set(self.functions)
        self.assertNotIn("never", names)  # under #if 0
        self.assertNotIn("broken", names)  # in a branch that stops the build with #error
        self.assertTrue(self.found["balanced"])  # although that branch opens a bracket it never closes
        self.assertFalse(lang_cfamily.scan("int broken(int a {\n")["balanced"])
        wrapper = '#ifdef __cplusplus\nextern "C" {\n#endif\nint order_count(void);\n#ifdef __cplusplus\n}\n#endif\n'
        found = lang_cfamily.scan(wrapper, "c")
        self.assertEqual([f["name"] for f in found["functions"]], ["order_count"])
        self.assertTrue(found["balanced"])

    def test_names_that_macros_build_and_macros_among_the_words(self):
        found = lang_cfamily.scan(BUILT_NAMES_C, "c")
        functions = {f["name"]: f for f in found["functions"]}
        self.assertEqual(list(functions), ["Cost", "Read", "class_of"])  # FN(Cost) and PRIVATE(Read)
        self.assertEqual([name for name, _ in functions["Cost"]["params"]], ["slot", "flags"])
        self.assertEqual([name for name, _ in functions["Cost"]["locals"]], ["out", "next", "entry", "first"])
        self.assertEqual(functions["Read"]["line"], functions["Read"]["name_line"] - 1)  # its type is on the line above
        # class, new and template are names in C
        self.assertEqual([name for name, _ in functions["class_of"]["params"]], ["class", "new", "template"])
        slot, anonymous = found["types"]
        self.assertEqual((slot["name"], slot["aliases"]), ("Slot", ["Slot"]))
        self.assertEqual([name for name, _, _ in slot["fields"]], ["ptr", "size"])
        # COLOURS(AS_ENUM) writes constants of its own: it is not one
        self.assertEqual([name for name, _ in anonymous["enumerators"]], ["kGuardSize", "kPlain"])
        self.assertEqual(
            [(v["name"], v["extern"], v["static"]) for v in found["values"]],
            [("entry_list", True, False), ("kOrder", False, True)],
        )
        self.assertFalse(functions["Cost"]["static"])  # nothing in this file says what API_INLINE means

    def test_macros_mean_what_the_included_files_say(self):
        files = {
            "src/orders.c": BUILT_NAMES_C,
            "src/port/def.inc": "#ifdef __cplusplus\n#define API_INLINE inline\n#else\n"
            '#define API_INLINE static inline\n#endif\n#include <stdint.h>\n#include "../shared/base.h"\n',
            "src/shared/base.h": "#define RESTRICT __restrict\n",
            "other/port/def.inc": "#define API_INLINE\n",
            "unrelated.h": "#define API_INLINE extern\n",
        }
        views = {path: lang_cfamily.shared_view(text, "c") for path, text in files.items()}
        includes = {path: view[0] for path, view in views.items()}
        bodies = {path: view[1] for path, view in views.items()}
        edges = lang_cfamily.include_edges(includes, list(files))
        self.assertEqual(edges["src/orders.c"], ["src/port/def.inc"])  # beside the file, not other/port/def.inc
        self.assertEqual(edges["src/port/def.inc"], ["src/shared/base.h"])  # <stdint.h> is not the repo's
        reach = lang_cfamily.macros_in_reach("src/orders.c", edges, bodies)
        self.assertEqual(sorted(reach), ["API_INLINE", "RESTRICT"])  # through def.inc, and not from unrelated.h
        self.assertEqual(reach["API_INLINE"], [{"static", "inline"}])  # the __cplusplus branch is not C's
        cost = {f["name"]: f for f in lang_cfamily.scan(BUILT_NAMES_C, "c", reach)["functions"]}["Cost"]
        self.assertTrue(cost["static"] and cost["inline"])

    def test_an_include_is_looked_for_beside_the_file_then_by_its_path(self):
        index = lang_cfamily.include_index(
            ["a/x.h", "b/x.h", "a/m.c", "third_party/upb/upb/port/def.inc", "zutil.h", "lib/a/conf.h", "lib/b/conf.h"]
        )
        resolve = lang_cfamily.resolve_include
        self.assertEqual(resolve("a/m.c", "x.h", True, index), "a/x.h")
        self.assertEqual(resolve("a/m.c", "../zutil.h", True, index), "zutil.h")
        self.assertEqual(resolve("a/m.c", "upb/port/def.inc", True, index), "third_party/upb/upb/port/def.inc")
        self.assertIsNone(resolve("c/m.c", "x.h", True, index))  # two files end that way and neither is nearer
        self.assertEqual(resolve("lib/a/m.c", "conf.h", False, index), "lib/a/conf.h")  # the nearer of the two
        self.assertIsNone(resolve("a/m.c", "stdio.h", False, index))
        # read from its folder 'absl', a repo names its own files from the folder above
        absl = lang_cfamily.include_index(["base/config.h", "debugging/stacktrace.h", "debugging/stacktrace.cc"])
        self.assertEqual(resolve("debugging/stacktrace.cc", "absl/debugging/stacktrace.h", True, absl),
                         "debugging/stacktrace.h")


STORE_H = """#ifndef STORE_H
#define STORE_H

#include <stddef.h>
#include "port/defs.h"

#define STORE_MAX_ROWS 64
#define store_default_name "main"

typedef struct store_row {
    int rawValue;
} store_row;

typedef struct ZSTD_CCtx_s ZSTD_CCtx;
typedef struct RowBuffer RowBuffer;

enum store_state { STORE_OPEN, STORE_CLOSED, kStoreBroken };

/* Loads every row of the store. */
int store_load_rows(const char *path, store_row *rows);

int store_save_rows(const char *path); /* writes them back */

int store_count(void);
int ZSTD_compressBound(int size);
int LZ4_compress(int size);
int storeFlush(void);

#endif
"""

STORE_C = """#include "store.h"
#include <stdio.h>

static const int max_open = 4;

LOCAL int helper_value(int rawValue)
{
    int second_row = 0, firstRow = rawValue;
    char *n;
    return second_row + firstRow;
}

int store_load_rows(const char *path, store_row *rows)
{
    FILE *in = fopen(path, "r");
    return in != NULL;
}

/* Counts the rows. */
int store_count(void) { return 0; }

int store_save_rows(const char *path) { return 0; }

int storeFlush(void) { return 0; }

int main(void) { return 0; }
"""

STORE_REPO = {"src/store.h": STORE_H, "src/store.c": STORE_C, "src/port/defs.h": "#define LOCAL static\n"}


IDIOMS_C = """/* orders.c: keeps the orders of one shop. */
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "orders.h"

#define ORDER_NEW 1
#define ORDER_PAID 2
#define ORDER_SENT 3
#define ORDER_MAX(a, b) ((a) > (b) ? (a) : (b))
#define ORDER_LOG(...) fprintf(stderr, __VA_ARGS__)

enum order_kind { KIND_ONE, KIND_TWO };

typedef struct order {
    uint32_t id;
    long total;
    size_t count;
    int len;
    bool is_paid;
    bool done;
} order_t;

struct shelf {
    unsigned short slots;
};

static int orders_seen = 0;
const int order_limit = 8;

/* NOLINT(bugprone-branch-clone) */
#pragma GCC diagnostic ignored "-Wunused"

/** Returns the order's total. @param o the order */
static inline long order_total(const order_t *o) { return o->total; }

int order_helper(int n)
{
    return n + 1;
}

static int order_copy(char *dst, const char *src, size_t n) {
    char *buf = malloc(n * 2);
    char *name = (char *)malloc(sizeof(order_t));
    order_t *more = calloc(n, sizeof *more);
    if (!buf)
        goto fail;
    memset(name, 0, n);
    strcpy(dst, src);
    buf = realloc(buf, n * 4);
    char *grown = realloc(name, n);
    int fresh = atoi(src);
    for (int i = 0; i < 2; i++) {
        fresh += i;
    }
    char stack[n + 1];
    printf(src);
    switch (fresh) {
    case 1:
        break;
    }
    switch (n) {
    case 2:
        break;
    default:
        break;
    }
    assert(fresh > 0);
    system("ls");
    pthread_create(0, 0, 0, 0);
    snprintf(dst, n, "%d", fresh);
    if (fresh) return -EINVAL;
    return 0;
fail:
    return -1;
}
"""

IDIOMS_TEST_C = """#include <cmocka.h>
#include "orders.h"

// TODO(ana): cover refunds
static void test_order_total(void **state) {
    assert_int_equal(order_total(0), 0);
}
"""

LINKAGE_REPO = {
    "src/orders.h": "int order_public(void);\n",
    "src/orders.c": (
        '#include "orders.h"\nint order_public(void) { return 1; }\nstatic int order_hidden(void) { return 2; }\n'
        "int order_loose(void) { return 3; }\nint order_shared(void) { return 4; }\n"
        "PyMODINIT_FUNC PyInit_orders(void) { return 0; }\nint main(void) { return 0; }\n"
    ),
    "src/report.c": "extern int order_shared(void);\nint report(void) { return order_shared(); }\n",
}


STORE_HPP = """\
#pragma once
#include <map>
#include <string>
#include "shelf.h"

namespace shop::detail {

using Count = std::size_t;
using namespace std;

/// A shelf of the store.
template <typename T, int N = 3>
class Shelf : public Base<T>, private Other {
  Q_OBJECT
 public:
  explicit Shelf(int size) : size_(size), items_{} {}
  Shelf(const Shelf&) = delete;
  virtual ~Shelf() = default;
  bool operator==(const Shelf& other) const { return size_ == other.size_; }
  operator bool() const noexcept;
  T get(std::map<int, std::string> index, int n) const override;
  static Shelf make();
  [[nodiscard]] int size() const { int doubled = size_ * 2; return doubled; }
  Py_ssize_t REFCNT() const noexcept { return size_; }

 private:
  enum class State : int { kEmpty, kFull };
  struct Slot { int row; T value; };
  enum level current {kLow};
  int size_ = 0;
  std::vector<T> items_;
  static constexpr int kMax = 4;
  friend class Store;
};

}  // namespace shop::detail

namespace {
int hidden(int a, std::true_type) {
  std::vector<int> values{1, 2};
  std::lock_guard<std::mutex> lock(mu);
  for (const auto& v : values) { a += v; }
  if (auto it = values.begin(); it != values.end()) { return *it; }
  if (ready && done(a)) { resize({a * b, a}); }
  auto check = [&](int n) -> bool * { int left = n; return nullptr; };
  struct Meta::Info info = Meta::read(a);
  return a < 3 ? a : 3;
}
}  // namespace

template <typename T>
T shop::detail::Shelf<T>::get(std::map<int, std::string> index, int n) const {
  auto found = index.find(n);
  return T{};
}

Store::Store(int capacity) noexcept : capacity_(capacity), name_("store") {
  int unused = 0;
}

Store::~Store() {}
std::ostream& operator<<(std::ostream& out, const Store& store) { return out; }
Store global_store(4, "main");
int counter{0};
template class Shelf<int>;

class Store::Aisle : public Base {
  EXPORT_METHODS
  int count() const;
};

void NOINLINE(Store::load)() {}

TEST_CASE(store_opens) {
  int opened = 1;
}

template <typename U, std::enable_if_t<std::is_integral<U>::value && !std::is_same<U, bool>::value, int> = 0>
U twice(U u) { return u * 2; }

void flags(py::array_t<int, py::array::c_style | py::array::forcecast> image) {}

RealStore::RealStore()
#ifdef _WIN32
: handle_(nullptr) {
}
#else
{}
#endif

int after_branch() { return 1; }
"""


class CppScanTest(unittest.TestCase):
    def setUp(self):
        self.found = lang_cfamily.scan(STORE_HPP, "cpp")

    def function(self, owner, name, line=None):
        """Return the one function of the fixture with this owner and name (and name line)."""
        listed = [f for f in self.found["functions"] if (f["owner"], f["name"]) == (owner, name)]
        listed = [f for f in listed if line is None or f["name_line"] == line]
        self.assertEqual(len(listed), 1, (owner, name, [f["name_line"] for f in listed]))
        return listed[0]

    def test_template_brackets_pair_and_comparisons_do_not(self):
        text = "std::map<int, std::vector<int>> m; bool x = a < b && c > d; f(i < n, j > 2);"
        marked = lang_cfamily.mark_angles(lang_cfamily.code_tokens(text, "cpp", lang_cfamily.CODE))
        self.assertEqual("".join(tok[0] for tok in marked if tok[0] in "<>‹›"), "‹‹››<><>")
        self.assertTrue(self.found["balanced"])
        self.assertEqual(self.function("", "twice")["params"], [("u", "U")])  # '&&' and '= 0' in 'template <...>'
        self.assertEqual(  # '|' joins two flags among template arguments; '::' and '<...>' are written close
            self.function("", "flags")["params"],
            [("image", "py::array_t<int, py::array::c_style | py::array::forcecast>")],
        )

    def test_a_literal_operator_is_named_with_its_suffix(self):
        text = (
            'long double operator""_km(long double v) { return v * 1000; }\n'
            'unsigned operator "" _bits(unsigned long long v) { return v; }\n'
            'namespace units { std::string operator""_s(const char* s, size_t n) { return {s, n}; } }\n'
            'double far() { return 2.0_km + f("x"_s, \'c\'_ch); }\n'
        )
        found = lang_cfamily.scan(text, "cpp")
        functions = [(f["owner"], f["name"], f["kind"], [name for name, _ in f["params"]]) for f in found["functions"]]
        operators = [("", 'operator""_km', "operator", ["v"]), ("", 'operator""_bits', "operator", ["v"])]
        operators.append(("", 'operator""_s', "operator", ["s", "n"]))
        self.assertEqual(functions, [*operators, ("", "far", "function", [])])
        # the lexer keeps a suffix in its literal; the reader of structure sees it as the word after the value
        words = [tok[0] for tok in lang_cfamily.code_tokens(text.splitlines()[3], "cpp", lang_cfamily.CODE)]
        self.assertEqual(words[-9:], ["(", '"', "_s", ",", '"', "_ch", ")", ";", "}"])

    def test_a_class_and_its_members(self):
        shelf = next(t for t in self.found["types"] if t["name"] == "Shelf")
        self.assertEqual(
            (shelf["kind"], shelf["line"], shelf["space"], shelf["template"]), ("class", 13, "shop::detail", True)
        )
        self.assertEqual(shelf["bases"], ["Base<T>", "Other"])
        self.assertEqual([(n, kind) for n, kind, _ in shelf["fields"]],
                         [("current", "enum level"), ("size_", "int"), ("items_", "std::vector<T>")])
        self.assertEqual([n for n, _, _ in shelf["statics"]], ["kMax"])
        self.assertEqual(shelf["field_access"], ["private", "private", "private"])
        nested = {t["name"]: t for t in self.found["types"] if t["owner"] == "Shelf"}
        self.assertEqual((nested["State"]["scoped"], nested["State"]["access"]), (True, "private"))
        self.assertEqual([n for n, _ in nested["State"]["enumerators"]], ["kEmpty", "kFull"])
        self.assertEqual([n for n, _, _ in nested["Slot"]["fields"]], ["row", "value"])
        aisle = next(t for t in self.found["types"] if t["name"] == "Aisle")
        self.assertEqual((aisle["owner"], aisle["bases"]), ("Store", ["Base"]))  # 'class Store::Aisle : public Base'

    def test_methods_say_what_kind_they_are(self):
        made = self.function("Shelf", "Shelf", 16)
        facts = (made["kind"], made["explicit"], made["access"], made["space"])
        self.assertEqual(facts, ("constructor", True, "public", "shop::detail"))
        self.assertEqual(made["params"], [("size", "int")])
        self.assertIsNotNone(made["body"])  # after the initialiser list ': size_(size), items_{}'
        copied = self.function("Shelf", "Shelf", 17)
        self.assertEqual((copied["special"], copied["body"]), ("delete", None))
        gone = self.function("Shelf", "~Shelf")
        self.assertEqual((gone["kind"], gone["virtual"], gone["special"]), ("destructor", True, "default"))
        self.assertEqual((self.function("Shelf", "operator==")["kind"], self.function("Shelf", "operator==")["const"]),
                         ("operator", True))
        self.assertEqual(self.function("Shelf", "operator bool")["kind"], "conversion")
        declared = self.function("Shelf", "get", 21)
        self.assertEqual((declared["override"], declared["const"], declared["body"]), (True, True, None))
        self.assertEqual(declared["params"], [("index", "std::map<int, std::string>"), ("n", "int")])
        self.assertTrue(self.function("Shelf", "make")["static"])
        self.assertEqual(self.function("Shelf", "size")["locals"], [("doubled", 23)])  # after [[nodiscard]]
        self.assertTrue(self.function("Shelf", "REFCNT")["const"])  # a method named in capitals

    def test_definitions_out_of_their_class(self):
        get = self.function("Shelf", "get", 52)  # 'shop::detail::Shelf<T>::get': shop and detail are namespaces
        self.assertEqual(
            (get["kind"], get["line"], get["template"], get["const"], get["access"]), ("method", 51, True, True, None)
        )
        built = self.function("Store", "Store")
        # 'Store::Store(int capacity) noexcept : capacity_(capacity), ...'
        self.assertEqual((built["kind"], built["locals"]), ("constructor", [("unused", 58)]))
        self.assertEqual(self.function("Store", "~Store")["kind"], "destructor")
        self.assertEqual(self.function("", "operator<<")["kind"], "operator")
        self.assertEqual(self.function("Store", "load")["kind"], "method")  # 'NOINLINE(Store::load)()'
        # below a macro that may write a label of its own
        self.assertEqual(self.function("Store::Aisle", "count")["access"], "unknown")
        self.assertEqual(self.function("Shelf", "Shelf", 16)["access"], "public")  # Q_OBJECT, then 'public:'

    def test_variables_and_what_is_not_a_function(self):
        values = [(v["name"], v["line"]) for v in self.found["values"]]
        self.assertEqual(values, [("global_store", 63), ("counter", 64)])
        self.assertTrue(self.function("", "TEST_CASE")["macro"])  # a macro writes the function
        self.assertFalse([f for f in self.found["functions"] if f["name"] == "global_store"])
        self.assertEqual(self.function("RealStore", "RealStore")["end"], 86)  # the first #ifdef branch
        self.assertEqual(self.function("", "after_branch")["end"], 91)  # read past the '{}' of the #else branch

    def test_locals_of_a_body(self):
        hidden = self.function("", "hidden")
        self.assertEqual((hidden["internal"], hidden["space"]), (True, "(anonymous)"))
        self.assertEqual(hidden["params"], [("a", "int")])  # 'std::true_type' alone names no parameter
        self.assertEqual(  # 'ready && done(a)' tests and '{a * b, a}' is a list; a lambda's own variables count
            [name for name, _ in hidden["locals"]], ["values", "lock", "v", "it", "check", "left", "info"]
        )

    def test_namespaces_usings_and_aliases(self):
        self.assertEqual([(n["name"], n["line"], n["end"]) for n in self.found["namespaces"]],
                         [("shop::detail", 6, 36), ("", 38, 49)])
        self.assertEqual([(u["namespace"], u["space"]) for u in self.found["usings"]], [("std", "shop::detail")])
        self.assertEqual([(t["name"], t["using"]) for t in self.found["typedefs"]], [("Count", True)])
        self.assertEqual([name for name, _ in self.found["macro_calls"]], ["Q_OBJECT", "EXPORT_METHODS"])

    def test_namespaces_and_classes_of_included_headers(self):
        header = "namespace shop { namespace kit { struct Tool; } }\nnamespace robot { struct robot; }\n"
        _, shared = lang_cfamily.shared_view(header, "cpp")
        text = "void shop::kit::Tool::run() {}\nnamespace robot {\nvoid robot::move() {}\n}\n"
        owners = [(f["owner"], f["kind"]) for f in lang_cfamily.scan(text, "cpp", shared)["functions"]]
        self.assertEqual(owners, [("Tool", "method"), ("robot", "method")])  # robot::robot is a class in robot
        alone = [(f["owner"], f["kind"]) for f in lang_cfamily.scan(text, "cpp")["functions"]]
        self.assertEqual(alone[0], ("shop::kit::Tool", "method"))  # without the header shop and kit may be classes
        self.assertEqual(lang_cfamily.shared_view(header, "c")[1], {})

    def test_annotations_after_names_and_return_types_after_parameters(self):
        text = (
            "void DefaultFunc();\n"
            "AtomicHook<void (*)()> hook(DefaultFunc);\n"
            "absl::Mutex guard(absl::kConstInit);\n"
            "template <typename T, size_t N>\n"
            "auto ArraySizeHelper(const T (&array)[N]) -> char (&)[N];\n"
            "auto twice(int n) -> decltype(n + n) { int doubled = n + n; return doubled; }\n"
            "class Cache {\n"
            " public:\n"
            "  int Size() const ABSL_LOCKS_EXCLUDED(mu_);\n"
            "  void Load(Order* order ABSL_ATTRIBUTE_UNUSED, int count) ABSL_EXCLUSIVE_LOCKS_REQUIRED(mu_);\n"
            " private:\n"
            "  std::mutex mu_;\n"
            "  int size_ ABSL_GUARDED_BY(mu_) = 0;\n"
            "  std::string name_ ABSL_GUARDED_BY(mu_);\n"
            "  const size_t LIMIT;\n"
            "};\n"
            "enum class LogSeverity : int;\n"
        )
        found = lang_cfamily.scan(text, "cpp")
        functions = {f["name"]: f for f in found["functions"]}
        self.assertEqual(list(functions), ["DefaultFunc", "ArraySizeHelper", "twice", "Size", "Load"])
        self.assertEqual([v["name"] for v in found["values"]], ["hook", "guard"])  # DefaultFunc is handed to hook
        self.assertEqual([name for name, _ in functions["ArraySizeHelper"]["params"]], ["array"])
        self.assertEqual(functions["twice"]["locals"], [("doubled", 6)])
        self.assertTrue(functions["Size"]["const"])
        self.assertEqual(functions["Load"]["params"], [("order", "Order *"), ("count", "int")])
        cache = next(t for t in found["types"] if t["name"] == "Cache")
        self.assertEqual([name for name, _, _ in cache["fields"]], ["mu_", "size_", "name_", "LIMIT"])

    def test_what_a_body_holds_besides_its_variables(self):
        text = (
            "auto make(HC handle) {\n"
            "  class Impl final : public Destination {\n"
            "   public:\n"
            "    void Orphaned() override {}\n"
            "    HC handle_;\n"
            "  };\n"
            "  alignas(16) static constexpr Node empty_node;\n"
            "  static const Table table = {\n"
            "      [](const Buffer& value) { auto* p = value.pointer; use(p); },\n"
            "  };\n"
            "  class Promise {\n"
            "    int Poll() { auto ready = impl_(); return ready; }\n"
            "  };\n"
            "  return Impl();\n"
            "}\n"
            "void add(Data* data, size_t offset, void (Filter::Call::*)(int), void (Filter::Call::*done)(int));\n"
        )
        found = lang_cfamily.scan(text, "cpp")
        make = next(f for f in found["functions"] if f["name"] == "make")
        self.assertEqual(make["locals"], [("empty_node", 7), ("table", 8), ("p", 9)])  # not the members of Impl
        add = next(f for f in found["functions"] if f["name"] == "add")
        self.assertEqual([name for name, _ in add["params"]], ["data", "offset", "done"])

    def test_friends_defaults_and_macros_above_blank_lines(self):
        text = (
            "namespace absl {\n"
            "ABSL_NAMESPACE_BEGIN\n"
            "\n"
            "class once_flag;\n"
            "class Mask {\n"
            " private:\n"
            "  friend bool operator==(const Mask& a, const Mask& b) { return a.bits_ == b.bits_; }\n"
            "  Mask(Mask&& other) noexcept(\n"
            "      std::is_nothrow_move_constructible<int>::value) = default;\n"
            "};\n"
            "}\n"
        )
        found = lang_cfamily.scan(text, "cpp")
        self.assertEqual(found["values"], [])  # 'class once_flag;' declares a class
        self.assertEqual(found["macro_calls"], [("ABSL_NAMESPACE_BEGIN", 2)])
        equal = next(f for f in found["functions"] if f["name"] == "operator==")
        self.assertEqual((equal["owner"], equal["friend"], equal["access"]), ("", True, None))
        moved = next(f for f in found["functions"] if f["name"] == "Mask")
        self.assertEqual((moved["special"], moved["end"]), ("default", 9))

    def test_macros_that_give_types_constraints_and_definitions_of_members(self):
        text = (
            "class Image {\n"
            "  const ElfW(Sym) *GetSym(const ElfW(Sym) *sym) const;\n"
            "  const ElfW(Ehdr) *ehdr_;\n"
            "  bool modified_ : 1 ABSL_GUARDED_BY(Guard());\n"
            "  uint64_t capacity_ : sizeof(Capacity) * 8;\n"
            "  std::pair<iterator, bool> insert(init_type&& value)\n"
            "      ABSL_ATTRIBUTE_LIFETIME_BOUND requires(!Assignable<init_type>::value) {\n"
            "    return emplace(std::move(value));\n"
            "  }\n"
            "};\n"
            "template <typename T>\n"
            "requires std::integral<T> && Small<T>\n"
            "T twice(T n);\n"
            "ABSL_CONST_INIT\n"
            "std::atomic<const void *> Image::base_(\n"
            "    debugging_internal::Image::kInvalidBase);\n"
            "ABSL_CONST_INIT std::atomic<GetCpuFn> Image::getcpu_fn_(\n    &InitAndGetCPU);\n"
            "std::vector<void*>* freelist ABSL_GUARDED_BY(Mutex())\n"
            "    ABSL_PT_GUARDED_BY(Mutex()) = nullptr;\n"
            "int read(Kind kind) {\n"
            "  ElfW(auxv_t) aux;\n"
            "  ABSL_ATTRIBUTE_UNUSED const size_t original = 0;\n"
            "  [[maybe_unused]] const bool valid = true;\n"
            "  switch (kind) {\n"
            "    case Kind::kHeap:\n"
            "      Pointer pointer = load();\n"
            "  }\n"
            "}\n"
        )
        found = lang_cfamily.scan(text, "cpp")
        functions = {f["name"]: f for f in found["functions"]}
        self.assertEqual(list(functions), ["GetSym", "insert", "twice", "read"])
        self.assertEqual([name for name, _ in functions["GetSym"]["params"]], ["sym"])
        self.assertEqual([name for name, _ in functions["insert"]["params"]], ["value"])
        image = next(t for t in found["types"] if t["name"] == "Image")
        self.assertEqual([name for name, _, _ in image["fields"]], ["ehdr_", "modified_", "capacity_"])
        self.assertEqual([v["name"] for v in found["values"]], ["base_", "getcpu_fn_", "freelist"])
        self.assertEqual([name for name, _ in functions["read"]["locals"]], ["aux", "original", "valid", "pointer"])

    def test_nullability_lifetimes_and_annotations_on_the_next_line(self):
        text = (
            "class Quiet : public LogMessage {\n"
            " public:\n"
            "  Quiet(const char* absl_nonnull file, int line,\n"
            "        const char* absl_nonnull failure_msg)\n"
            "      ABSL_ATTRIBUTE_COLD;\n"
            "  int size()\n"
            "      const;\n"
            "  template <typename T>\n"
            "  Quiet& operator<< <const wchar_t*>(const wchar_t* absl_nullable const& v);\n"
            "  void Flush(const char* absl_nonnull);\n"
            "};\n"
            "template <typename T>\n"
            "AsText::AsText(T value ABSL_ATTRIBUTE_LIFETIME_BOUND, Field field ABSL_ATTRIBUTE_LIFETIME_BOUND) {}\n"
            "void UpdateSites() ABSL_UNLOCK_FUNCTION(mutex)\n"
            "    ABSL_LOCKS_EXCLUDED(SitesMutex()) {\n"
            "  static absl::NoDestructor<absl::Mutex> sites_mutex ABSL_ACQUIRED_AFTER(\n"
            "      mutex);\n"
            "}\n"
            "ABSL_CONST_INIT absl::base_internal::SpinLock mutex(\n"
            "    absl::base_internal::SCHEDULE_KERNEL_ONLY);\n"
            "template <typename Ptr>\n"
            "using pointer_traits ABSL_DEPRECATE_AND_INLINE() = std::pointer_traits<Ptr>;\n"
            "template <typename Tag, int period>\n"
            "std::atomic<int> Sampler<Tag, period>::period_(period);\n"
            "CHECK_ALIAS(1);\n"
            "namespace absl {\n"
            "ABSL_NAMESPACE_BEGIN\n"
            "class Cord;\n"
            "}\n"
            "BENCHMARK_TEMPLATE(BM_Load, const char*)\n"
            "    ->Arg(8);\n"
            "struct Flat {\n"
            "  template <typename T, typename = std::enable_if_t<std::is_enum<T>{} && !Small<T>{}>>\n"
            "  Flat(T value);\n"
            "  template <typename... Args>\n"
            "  static Flat* New(size_t len, Args... args ABSL_ATTRIBUTE_UNUSED);\n"
            "};\n"
        )
        found = lang_cfamily.scan(text, "cpp")
        functions = [(f["owner"], f["name"], f["name_line"]) for f in found["functions"]]
        self.assertEqual(functions, [("Quiet", "Quiet", 3), ("Quiet", "size", 6), ("Quiet", "operator<<", 9),
                                     ("Quiet", "Flush", 10), ("AsText", "AsText", 13), ("", "UpdateSites", 14),
                                     ("Flat", "Flat", 34), ("Flat", "New", 36)])
        self.assertEqual([name for name, _ in found["functions"][0]["params"]], ["file", "line", "failure_msg"])
        self.assertEqual(found["functions"][3]["params"], [])  # 'absl_nonnull' names no parameter
        self.assertEqual(found["functions"][4]["params"], [("value", "T"), ("field", "Field")])
        self.assertEqual(found["functions"][5]["locals"], [("sites_mutex", 16)])
        # 'CHECK_ALIAS(1);' and 'BENCHMARK_TEMPLATE(...)->Arg(8);' call macros; 'class Cord;' below one declares a class
        self.assertEqual([v["name"] for v in found["values"]], ["mutex", "period_"])
        self.assertEqual(
            found["macro_calls"], [("CHECK_ALIAS", 25), ("ABSL_NAMESPACE_BEGIN", 27), ("BENCHMARK_TEMPLATE", 30)]
        )
        self.assertEqual([t["name"] for t in found["typedefs"]], ["pointer_traits"])
        # Flat is read past a value made among template arguments, 'is_enum<T>{}'; a pack's name stands before a macro
        self.assertEqual([name for name, _ in found["functions"][7]["params"]], ["len", "args"])

    def test_an_annotation_before_the_initialisers_and_a_friend_in_a_namespace(self):
        text = (
            "class Holder {\n"
            "  friend class absl::Status;\n"
            "};\n"
            "namespace absl {\n"
            "class Status {\n"
            "  static Status Make(int message);\n"
            "};\n"
            "absl::Status absl::Status::Make(int message) { return Status(); }\n"
            "}  // namespace absl\n"
            "class Scope {\n"
            " public:\n"
            "  Scope(Info* info, int method)\n"
            "      LOCK_FUNCTION(info)\n"
            "      : info_(info) {}\n"
            "  Scope(const char* s)  // NOLINT\n"
            "      __attribute__((enable_if(Valid(s), \"bad format trap\")))\n"
            "      : info_(nullptr) {}\n"
            " private:\n"
            "  Info* info_ __attribute__((unused)) = nullptr;\n"
            "};\n"
            "#define TIMEOUT_DEFAULT 0\n"
            "#define WORD unsigned long\n"
            "std::atomic<int> g_timeout(\n"
            "    TIMEOUT_DEFAULT);\n"
            "int lookup(WORD);\n"
            "struct Shared {\n"
            "  int count;\n"
            "} ALIGN_STRUCT(CACHELINE_SIZE);\n"
            "class Pool {\n"
            "  struct Shard {\n"
            "    int busy;\n"
            "  } ALIGN_STRUCT(CACHELINE_SIZE);\n"
            "  Shard shards_[4];\n"
            "};\n"
        )
        # 'friend class absl::Status;' names no class absl, so absl:: in a qualifier is the namespace
        self.assertEqual(lang_cfamily.class_words(text), {"Holder", "Status", "Scope", "Shared", "Pool", "Shard"})
        found = lang_cfamily.scan(text, "cpp")
        functions = [(f["owner"], f["name"], f["name_line"], [p for p, _ in f["params"]]) for f in found["functions"]]
        self.assertEqual(functions, [("Status", "Make", 6, ["message"]), ("Status", "Make", 8, ["message"]),
                                     ("Scope", "Scope", 12, ["info", "method"]), ("Scope", "Scope", 15, ["s"]),
                                     ("", "lookup", 25, [])])
        self.assertEqual([f["kind"] for f in found["functions"]][2:4], ["constructor", "constructor"])
        self.assertEqual(found["types"][2]["fields"], [("info_", "Info *", 19)])
        # a macro that stands for a number is a value: 'g_timeout(TIMEOUT_DEFAULT)' makes a variable, and
        # 'ALIGN_STRUCT(CACHELINE_SIZE)' after a body aligns the type; it builds no name from CACHELINE_SIZE
        self.assertEqual([v["name"] for v in found["values"]], ["g_timeout"])
        self.assertEqual([t["name"] for t in found["types"]][3:], ["Shared", "Pool", "Shard"])
        self.assertEqual([name for name, _, _ in found["types"][4]["fields"]], ["shards_"])

    def test_the_arguments_of_a_standard_template_may_hold_conditions(self):
        text = (
            "template <typename F>\n"
            "auto Make(std::enable_if_t<!Traits<F>::value &&\n"
            "                               !Traits<ResultOf<F()>>::is_poll() &&\n"
            "                               !std::is_same_v<ResultOf<F()>, void>,\n"
            "                           Token>,\n"
            "          F&& f) {\n"
            "  return f;\n"
            "}\n"
            "bool Inside(int i, int j, int a, int b) {\n"
            "  bool inside = i < std::max(a, b) && j > 0;\n"
            "  return inside;\n"
            "}\n"
        )
        found = lang_cfamily.scan(text, "cpp")
        # the first parameter has a type and no name; 'i < std::max(a, b) && j > 0' compares
        self.assertEqual([(f["name"], [p for p, _ in f["params"]]) for f in found["functions"]],
                         [("Make", ["f"]), ("Inside", ["i", "j", "a", "b"])])
        self.assertEqual(found["functions"][1]["locals"], [("inside", 10)])
        start = text.index("  bool inside")
        compared = [tok[0] for tok in found["toks"] if start <= tok[1] < text.index("\n", start)]
        self.assertEqual((compared.count("<"), compared.count("‹")), (1, 0))

    def test_a_macro_after_a_type_alone_is_still_the_name(self):
        text = (
            "static const size_t MAX_SIZE = 4;\nstruct stat STAT_BUF;\nvoid run(PyObject UNUSED(args));\n"
            "typedef ZPOS64_T (ZCALLBACK *tell_func)(voidpf stream);\ntypedef void (callback_fn)(void *data);\n"
            "typedef void* alloc_func(alloc_t* alloc, size_t* actual_size);\n"
            "struct EXPORT order;\n"
            "int hash(int n) {\n    U32 const current = n;\n    UNUSED const size_t original = n;\n"
            "    U32 const *at = &current;\n    return current;\n}\n"
            "struct saver {\n    const struct LLM_KV kv;\n};\n"
        )
        found = lang_cfamily.scan(text, "c")
        self.assertEqual([v["name"] for v in found["values"]], ["MAX_SIZE", "STAT_BUF"])
        self.assertEqual([name for name, _ in found["functions"][0]["params"]], ["args"])
        self.assertEqual([t["name"] for t in found["typedefs"]], ["tell_func", "callback_fn", "alloc_func"])
        self.assertEqual([name for name, _ in found["functions"][1]["locals"]], ["current", "original", "at"])
        # 'struct EXPORT order;' declares a type; with a qualifier, 'const struct LLM_KV kv;' declares kv
        self.assertEqual(found["types"][-1]["fields"], [("kv", "const struct LLM_KV", 15)])


def c_file_with_functions(count):
    """Return a C file with a header and count documented functions of ten lines each; every third
    sits in an #ifdef group and every fifth is led by a macro call on the line above."""
    header = "/* Copyright notice. */\n#include <stdio.h>\n#include \"store.h\"\n\n#define STEP_LIMIT 4\n"
    parts = []
    for i in range(count):
        guarded, led = i % 3 == 1, i % 5 == 4
        parts.append(
            "\n" + ("#ifdef STORE_FAST\n" if guarded else "") + f"/* step{i:02d}_value explains itself. */\n"
            + ("DEPRECATED(\"use another\")\n" if led else "") + f"static int step{i:02d}_value(int n)\n{{\n"
            + "    n += STEP_LIMIT; /* { */\n" * 6 + "    return n;\n}\n" + ("#endif\n" if guarded else "")
        )
    return header + "".join(parts)


class CChunkTest(Tmp):
    def test_a_large_file_is_cut_at_declarations_and_keeps_its_includes(self):
        text = c_file_with_functions(12)
        lines = text.splitlines()
        header_end, spans = lang_c.chunk(text, 150)
        self.assertEqual(lines[header_end - 1], '#include "store.h"')  # the header runs to the last include
        self.assertGreater(len(spans), 3)
        self.assertEqual((spans[0][0], spans[-1][1]), (header_end + 1, len(lines)))
        for (_, last), (first, _) in zip(spans, spans[1:]):
            self.assertEqual(first, last + 1)  # nothing is left out and nothing is shown twice
            # a chunk starts at a function's comment, or at the #ifdef that opens above it
            self.assertRegex(lines[first - 1], r"^(/\* step\d\d_value explains itself\. \*/|#ifdef STORE_FAST)$")

    def test_a_macro_that_leads_a_function_stays_with_it(self):
        text = c_file_with_functions(10)
        lines = text.splitlines()
        tops = [lines[first - 1] for first, _ in lang_c.chunk(text, 120)[1]]
        self.assertEqual(len(tops), 10)  # one function to a chunk
        self.assertEqual(tops[9], "/* step09_value explains itself. */")  # above DEPRECATED("use another")
        self.assertEqual(tops[4], "#ifdef STORE_FAST")  # step04 is both guarded and led

    def test_one_function_larger_than_a_chunk_is_cut_by_lines_and_a_broken_file_is_not_cut(self):
        text = "#include <stdio.h>\n\nvoid huge(void) {\n" + "    puts(\"x\");\n" * 400 + "}\n"
        header_end, spans = lang_c.chunk(text, 200)
        self.assertEqual(header_end, 1)
        self.assertGreater(len(spans), 2)
        self.assertEqual((spans[0][0], spans[-1][1]), (2, len(text.splitlines())))
        self.assertIsNone(lang_c.chunk("int broken(int a {\n", 200))

    def test_the_pipeline_shows_later_chunks_with_the_header_and_answers_still_resolve(self):
        config = self.write_repo({"src/big.c": c_file_with_functions(40)}, "[call]\nmax_unit_tokens = 300\n")
        self.assertEqual(main(["--config", config, "run-all", "--no-checkpoints"]), 0)
        work = self.tmp / "stdx-work"
        units = [u for u in read_jsonl(work / "plan" / "units.jsonl") if u["path"] == "src/big.c"]
        self.assertGreater(len(units), 1)
        later = [u for u in units if u["start"] > 4]
        self.assertTrue(later and all(u["header_end"] == 3 for u in later))
        self.assertEqual(read_jsonl(work / "obs" / "rejects.jsonl"), [])


class CGraphTest(Tmp):
    FILES = {
        "src/orders.c": (
            '#include <stdio.h>\n#include "orders.h"\n#include "stock.h"\nint orders_count(void) { return 0; }\n'
        ),
        "src/orders.h": '#include "util/types.h"\nint orders_count(void);\n',
        "src/stock.c": '#include "stock.h"\n#include "../src/orders.h"\nint stock_left(void) { return 0; }\n',
        "src/stock_internal.h": '#include "stock.h"\n',
        "src/stock_check.c": '#include "stock_internal.h"\nint stock_check(void) { return 0; }\n',
        "src/util/types_impl.h": '#include "types.h"\n',
        "include/stock.h": "int stock_left(void);\n",
        "src/util/types.h": "typedef int order_id;\n",
        "src/main.c": '#include "orders.h"\n#include <zlib.h>\nint main(void) { return orders_count(); }\n',
        "a/codec.h": "int codec(void);\n",
        "b/codec.h": "int codec(void);\n",
        "b/codec.c": '#include "codec.h"\nint codec(void) { return 0; }\n',
    }

    def imports(self):
        return {path: lang_c.measure(text, path)["imports"] for path, text in self.FILES.items()}

    def test_a_source_file_and_its_header_are_one_module(self):
        names = lang_c.module_names(sorted(self.FILES))
        self.assertEqual(names["src/orders.c"], "src/orders.[ch]")
        self.assertEqual(names["src/orders.h"], "src/orders.[ch]")
        self.assertEqual(names["include/stock.h"], "src/stock.[ch]")  # the only stock.h and the only stock.c
        self.assertEqual(names["b/codec.h"], "b/codec.[ch]")  # beside its source, although a/codec.h exists
        self.assertEqual(names["a/codec.h"], "a/codec.h")
        self.assertEqual(names["src/main.c"], "src/main.c")
        self.assertEqual(names["src/stock_internal.h"], "src/stock.[ch]")  # the private part of stock
        self.assertEqual(names["src/util/types_impl.h"], "src/util/types_impl.h")  # no types.c to belong to

    def test_two_modules_that_include_each_others_headers_are_a_cycle(self):
        edges, cycles = lang_c.repo_graph(self.tmp, self.imports())
        self.assertEqual(edges["src/orders.[ch]"], {"src/stock.[ch]", "src/util/types.h"})
        self.assertEqual(edges["src/stock.[ch]"], {"src/orders.[ch]"})  # stock_internal.h includes stock.h
        self.assertEqual(edges["src/stock_check.c"], {"src/stock.[ch]"})
        self.assertEqual(edges["src/main.c"], {"src/orders.[ch]"})  # <stdio.h> and <zlib.h> are not the repo's
        self.assertEqual(edges["b/codec.[ch]"], set())  # its own header is no edge
        self.assertEqual(cycles, [["src/orders.[ch]", "src/stock.[ch]"]])

    def test_the_outline_tells_the_architecture_lens_about_the_graph(self):
        config = self.write_repo(self.FILES)
        for stage in ("inventory", "measure"):
            self.assertEqual(main(["--config", config, stage]), 0)
        outline = (self.tmp / "stdx-work" / "plan" / "outline" / "a.txt").read_text()
        self.assertIn("C IMPORT GRAPH: 8 modules, 6 internal imports, 1 import cycles", outline)
        self.assertIn("cycle: src/orders.[ch] <-> src/stock.[ch]", outline)
        self.assertIn("most imported: src/orders.[ch] (by 2 modules)", outline)


class CPackTest(Tmp):
    def options(self, text, path, context=None):
        found = {}
        for qid, option, line, anchor in lang_c.measure(text, path, context)["answers"]:
            found.setdefault(qid, {})[option] = (line, anchor)
        return found

    def test_memory_and_strings_are_read_from_the_calls(self):
        found = self.options(IDIOMS_C, "src/orders.c")
        self.assertEqual(found["C-03"], {"unbounded": (50, "strcpy")})
        # buf is tested before it is used; name is handed to memset first; more is never used again
        self.assertEqual(found["C-04"], {"checked": (44, "buf"), "not_checked": (45, "name")})
        self.assertEqual(found["C-05"], {"same_pointer": (51, "buf"), "temporary": (52, "grown")})
        self.assertEqual(
            found["C-06"], {"multiplied_in_malloc": (44, "malloc"), "calloc_or_reallocarray": (46, "calloc")}
        )
        self.assertEqual(found["C-19"], {"the_type": (45, "sizeof"), "the_object": (46, "sizeof")})
        self.assertEqual(found["C-20"], {"not_cast": (44, "malloc"), "cast": (45, "malloc")})
        self.assertEqual(found["C-13"], {"atoi_family": (53, "atoi")})
        self.assertEqual(found["C-14"], {"variable_format": (58, "printf(src")})
        self.assertEqual(found["C-23"], {"used": (57, "char stack[n + 1];")})
        self.assertEqual(found["TYP-08"], {"format_call": (72, "snprintf")})
        self.assertEqual(found["DEP-04"], {"shell_string": (70, "system")})

    def test_control_flow_and_layout_are_read_from_the_code(self):
        found = self.options(IDIOMS_C, "src/orders.c")
        self.assertEqual(found["C-02"], {"cleanup_label": (48, "goto fail")})
        self.assertEqual(found["C-15"], {"default_missing": (59, "switch"), "default_present": (63, "switch")})
        self.assertEqual(found["C-16"], {"unbraced": (47, "if"), "braced": (54, "for")})
        # order_total is written on one line and says nothing about where a brace goes
        self.assertEqual(found["C-17"], {"own_line": (39, "{"), "same_line": (43, "{")})
        self.assertEqual(found["C-18"], {"next_to_name": (36, "order_t *o")})
        self.assertEqual(
            found["C-21"], {"top_of_block": (44, "buf"), "after_statements": (52, "grown"), "in_for_header": (54, "i")}
        )
        self.assertEqual(found["C-24"], {"negative_errno": (73, "return -EINVAL;"), "minus_one": (76, "return -1;")})
        self.assertEqual(found["ERR-08"], {"used": (69, "assert")})
        self.assertEqual(found["TYP-10"], {"threads": (2, "pthread.h")})

    def test_types_names_and_comments_are_read_from_the_declarations(self):
        found = self.options(IDIOMS_C, "src/orders.c")
        self.assertEqual(found["C-07"], {"stdint": (17, "uint32_t"), "plain_types": (18, "long")})
        self.assertEqual(found["C-08"], {"size_t": (19, "count"), "signed_int": (20, "len")})
        self.assertEqual(found["C-10"], {"typedef": (16, "order"), "tag_only": (25, "shelf")})
        # ORDER_LOG takes variable arguments and could not be a function
        self.assertEqual(
            found["C-11"], {"function_like_macros": (11, "ORDER_MAX"), "static_inline": (36, "order_total")}
        )
        self.assertEqual(found["C-12"], {"block_comments": (1, "/*")})
        self.assertEqual(found["NAM-07"], {"prefixed": (21, "is_paid"), "not_prefixed": (22, "done")})
        self.assertEqual(found["DOC-02"], {"javadoc_doxygen": (35, "/** Returns the order's total. @param o ")})
        self.assertEqual(found["TYP-02"], {"present": (29, "orders_seen")})  # order_limit is const
        self.assertEqual(found["TYP-06"], {"enums": (14, "order_kind"), "string_or_int_literals": (8, "ORDER_NEW")})
        # neither the NOLINT nor the pragma under it says why
        self.assertEqual(found["SEC-06"], {"without_reason": (32, "NOLINT(bugprone-branch-clone) */")})

    def test_every_answer_cites_a_line_that_holds_its_anchor(self):
        for text, path in ((IDIOMS_C, "src/orders.c"), (IDIOMS_TEST_C, "tests/test_orders.c")):
            lines = text.splitlines()
            for qid, option, line, anchor in lang_c.measure(text, path)["answers"]:
                if line:
                    self.assertIn(anchor, lines[line - 1], (qid, option))

    def test_a_check_may_be_a_condition_a_comparison_or_a_checking_macro(self):
        text = (
            "void f(int n) {\n    char *a, *b, *c, *d;\n    if ((a = malloc(n)) == NULL) return;\n"
            "    b = malloc(n);\n    CHECK_ALLOC(b);\n    c = malloc(n);\n    ok = c != NULL;\n"
            "    d = malloc(n);\n    MEMZERO(d, n);\n}\nchar *g(int n) {\n    char *e = malloc(n);\n    return e;\n}\n"
        )
        found = self.options(text, "src/f.c")
        # a macro named for checking checks; MEMZERO only uses d; returning e hands the check to the caller
        self.assertEqual(found["C-04"], {"checked": (3, "a"), "not_checked": (8, "d")})
        lines = [line for qid, option, line, _ in lang_c.measure(text, "src/f.c")["answers"] if qid == "C-04"]
        self.assertEqual(sorted(lines), [3, 8])

    def test_a_literal_a_format_macro_and_a_translated_literal_are_all_literal_formats(self):
        text = 'void f(int n) {\n    fprintf(stderr, "%d", n);\n    printf(FMT_ROW, n);\n    printf(_("row"));\n}\n'
        self.assertEqual(self.options(text, "src/f.c")["C-14"], {"literal_only": (2, "fprintf")})
        with_reason = '/* the generated tables are large on purpose */\n#pragma GCC diagnostic ignored "-Woverlength"\n'
        pragma = '#pragma GCC diagnostic ignored "-Woverle'
        self.assertEqual(self.options(with_reason, "src/t.c")["SEC-06"], {"with_reason": (2, pragma)})

    def test_a_file_with_code_and_none_of_a_thing_says_so(self):
        found = self.options("int f(int n) { return n; }\n", "src/f.c")
        self.assertEqual(
            {qid: set(found[qid]) for qid in ("C-02", "C-03", "C-23", "ERR-08", "TYP-02")},
            {"C-02": {"not_used"}, "C-03": {"neither"}, "C-23": {"not_used"}, "ERR-08": {"not_used"},
             "TYP-02": {"absent"}},
        )
        self.assertNotIn("C-02", self.options("int f(int n);\n", "src/f.h"))  # a prototype has no code

    def test_a_test_file_answers_only_the_questions_about_tests_and_comments(self):
        found = self.options(IDIOMS_TEST_C, "tests/test_orders.c")
        self.assertEqual(found["C-22"], {"cmocka": (1, "cmocka.h")})
        self.assertEqual(found["DOC-07"], {"with_owner_or_ticket": (4, "TODO(ana): cover refunds")})
        self.assertEqual(found["C-12"], {"line_comments": (4, "//")})
        self.assertFalse({"C-02", "C-03", "C-17", "C-21", "ERR-08", "TYP-02"} & set(found))
        plain = self.options("int test_one(void) { return 0; }\n", "tests/test_one.c")
        self.assertEqual(plain["C-22"], {"own_macros_or_assert": (0, "")})

    def test_a_function_is_judged_static_only_against_what_the_repo_declares(self):
        self.write_repo(LINKAGE_REPO)
        context = lang_c.repo_context(self.tmp / "repo", [(path, "c") for path in LINKAGE_REPO])
        self.assertEqual(context["prototyped"]["order_shared"], {"src/report.c"})
        found = self.options(LINKAGE_REPO["src/orders.c"], "src/orders.c", context)
        # order_public is in the header, order_shared is declared by report.c, PyInit_orders carries an
        # export macro and main is main: only order_hidden and order_loose are judged
        self.assertEqual(found["C-09"], {"static": (3, "order_hidden"), "not_static": (4, "order_loose")})
        self.assertNotIn("C-09", self.options(LINKAGE_REPO["src/orders.c"], "src/orders.c"))  # not without the repo

    def test_the_top_level_prototypes_of_a_source_file_are_found(self):
        text = (
            "#define DECL(x) int x(void);\nextern int shared(void);\nint other(int a);\nstatic int hidden(void);\n"
            "typedef int (*handler)(int);\nint (*hook)(int);\nint defined(void) { int inner(void); return 0; }\n"
            "struct s { int f(void); };\n"
        )
        self.assertEqual(lang_c.prototyped_names(text), {"shared", "other"})

    def test_a_c_repo_asks_the_model_nothing_the_pack_answers(self):
        files = {**STORE_REPO, "src/orders.c": IDIOMS_C, "src/orders.h": "int order_helper(int n);\n"}
        config = self.write_repo(files)
        self.assertEqual(main(["--config", config, "run-all", "--no-checkpoints"]), 0)
        self.assertEqual(main(["--config", config, "check"]), 0)
        work = self.tmp / "stdx-work"
        asked = {q for call in read_jsonl(work / "plan" / "calls.jsonl") if call["lang"] == "c" for q in call["qids"]}
        self.assertEqual({q for q in asked if q.startswith("C-")}, set())
        self.assertFalse({"DOC-02", "TYP-06", "TYP-08", "DEP-04", "ERR-08", "TYP-02"} & asked)
        tallies = read_json(work / "tallies" / "tallies.json")["languages"]["c"]
        self.assertEqual((tallies["C-12"]["winner"], tallies["C-12"]["sources"]), ("block_comments", ["script"]))
        self.assertEqual(tallies["C-03"]["standing"], "split")  # store.c calls none, orders.c calls strcpy
        self.assertIn("#### C-12", read_text(work / "out" / "CODING_STANDARD.md"))


class CMeasureTest(Tmp):
    def options(self, text, path, context=None):
        found = {}
        for qid, option, line, anchor in lang_c.measure(text, path, context)["answers"]:
            found.setdefault(qid, {})[option] = (line, anchor)
        return found

    def context(self):
        """Write the store repo and return what its files tell each other."""
        self.write_repo(STORE_REPO)
        return lang_c.repo_context(self.tmp / "repo", [(path, "c") for path in STORE_REPO])

    def test_names_are_judged_with_a_library_prefix_set_aside(self):
        found = self.options(STORE_H, "src/store.h")
        # ZSTD_compressBound is camelCase behind its prefix; LZ4_compress is one word and says nothing
        self.assertEqual(
            found["NAM-01"], {"snake_case": (20, "store_load_rows"), "camelCase": (25, "ZSTD_compressBound")}
        )
        self.assertEqual(
            found["NAM-03"],
            {"snake_case": (10, "store_row"), "prefixed": (14, "ZSTD_CCtx"), "PascalCase": (15, "RowBuffer")},
        )
        # constants are macros with a value, enumerators and const variables; the guard STORE_H is none
        self.assertEqual(
            found["NAM-04"],
            {
                "UPPER_SNAKE": (7, "STORE_MAX_ROWS"),
                "same_as_variables": (8, "store_default_name"),
                "kPascalCase": (17, "kStoreBroken"),
            },
        )
        source = self.options(STORE_C, "src/store.c")
        self.assertEqual(source["NAM-02"], {"snake_case": (8, "second_row"), "camelCase": (8, "firstRow")})
        self.assertEqual(source["NAM-04"], {"same_as_variables": (4, "max_open")})
        self.assertNotIn("NAM-03", source)

    def test_every_answer_cites_a_line_that_holds_its_anchor(self):
        for text, path in ((STORE_H, "src/store.h"), (STORE_C, "src/store.c")):
            lines = text.splitlines()
            for qid, option, line, anchor in lang_c.measure(text, path)["answers"]:
                if line:
                    self.assertIn(anchor, lines[line - 1], (qid, option))

    def test_a_header_documents_what_it_declares(self):
        # a comment above the prototype, or behind it on its line; four of the six have neither
        self.assertEqual(self.options(STORE_H, "src/store.h")["DOC-01"], {"some": (20, "store_load_rows")})
        documented = "/* Counts. */\nint store_count(void);\n// Flushes.\nint store_flush(void);\n"
        self.assertEqual(self.options(documented, "a.h")["DOC-01"], {"all_or_nearly_all": (2, "store_count")})
        self.assertEqual(self.options("int store_count(void);\n", "a.h")["DOC-01"], {"none": (0, "")})
        self.assertNotIn("DOC-01", self.options("static int helper(void) { return 0; }\n", "a.c"))
        # a prototype in a source file is a forward declaration: the definition is what counts
        self.assertNotIn("DOC-01", self.options("/* Counts. */\nint store_count(void);\n", "a.c"))

    def test_a_source_file_is_read_with_what_its_headers_say(self):
        context = self.context()
        self.assertEqual(context["edges"]["src/store.c"], ["src/store.h"])
        self.assertEqual(context["edges"]["src/store.h"], ["src/port/defs.h"])
        self.assertEqual(context["documented"], {"store_load_rows", "store_save_rows"})
        self.assertIn("storeFlush", context["declared"])
        # alone, store.c shows one comment for five functions: helper_value is not known to be static
        self.assertEqual(self.options(STORE_C, "src/store.c")["DOC-01"], {"some": (20, "store_count")})
        alone = lang_c.measure(STORE_C, "src/store.c")
        self.assertIn("helper_value(rawValue)", alone["symbols"])
        # with its repo: LOCAL is static through store.h, and two more functions are documented in the header
        read = lang_c.measure(STORE_C, "src/store.c", context)
        self.assertIn("static helper_value(rawValue)", read["symbols"])
        self.assertIn(("DOC-01", "some", 13, "store_load_rows"), read["answers"])
        only_documented = STORE_C.replace("int storeFlush(void) { return 0; }\n", "")
        answers = lang_c.measure(only_documented, "src/store.c", context)["answers"]
        self.assertIn(("DOC-01", "all_or_nearly_all", 13, "store_load_rows"), answers)

    def test_a_type_prefix_is_set_aside_and_a_macro_without_a_value_is_no_constant(self):
        text = (
            "int Store_FromMemory(int size);\nint Store_close(void);\nint PyInit__store(void);\n"
            "int store_open_SLOW(void);\n#define STORE_EXPORT void\n#define StoreHasher HASHER()\n"
            "#define StoreLimit KB(4)\n"
        )
        found = self.options(text, "src/store.h")
        # Store_close and PyInit__store are a type's or module's name and one word: they say nothing
        self.assertEqual(found["NAM-01"], {"PascalCase": (1, "Store_FromMemory"), "other": (4, "store_open_SLOW")})
        # a type spelled in keywords and an argumentless call are not constants; KB(4) is one
        self.assertEqual(found["NAM-04"], {"other": (7, "StoreLimit")})
        kinds = {m["name"]: m["kind"] for m in lang_cfamily.scan(text, "c")["macros"]}
        self.assertEqual(kinds, {"STORE_EXPORT": "alias", "StoreHasher": "code", "StoreLimit": "constant"})

    def test_function_lengths_symbols_and_includes(self):
        measured = lang_c.measure(STORE_C, "src/store.c")
        self.assertEqual(measured["function_lines"], [6, 5, 1, 1, 1, 1])
        self.assertIn("store_load_rows(path, rows)", measured["symbols"])
        self.assertEqual(measured["imports"], ['"store.h"', "<stdio.h>"])
        header = lang_c.measure(STORE_H, "src/store.h")
        self.assertEqual(header["symbols"][:5], ["struct store_row", "enum store_state", "typedef ZSTD_CCtx",
                                                 "typedef RowBuffer", "store_load_rows(path, rows)"])
        self.assertIsNone(lang_c.measure("int broken(int a {\n", "broken.c"))

    def test_a_c_repo_is_measured_by_script_and_the_language_settles_what_it_settles(self):
        config = self.write_repo({**STORE_REPO, "src/broken.c": "int broken(int a {\n"})
        self.assertEqual(main(["--config", config, "run-all", "--no-checkpoints"]), 0)
        work = self.tmp / "stdx-work"
        script = [a for a in read_jsonl(work / "metrics" / "a.answers.jsonl") if a["lang"] == "c"]
        self.assertLessEqual({"NAM-01", "NAM-02", "NAM-03", "NAM-04", "DOC-01"}, {a["qid"] for a in script})
        by_file = {(a["path"], a["qid"]): a["option"] for a in script}
        self.assertEqual(by_file[("src/store.c", "DOC-01")], "some")  # three of four, two through the header
        asked = {q for call in read_jsonl(work / "plan" / "calls.jsonl") if call["lang"] == "c" for q in call["qids"]}
        settled = {"TYP-01", "STR-01", "STR-02", "ERR-02", "TYP-07"}
        self.assertFalse(asked & ({"NAM-01", "NAM-02", "NAM-03", "NAM-04", "DOC-01"} | settled))
        self.assertTrue(asked)  # the questions that need reading are still put to the model
        metrics = json.loads((work / "metrics" / "a.json").read_text())["languages"]["c"]
        self.assertEqual((metrics["files"], metrics["unparsed"]), (4, 1))
        self.assertEqual(metrics["function_lines_median"], 1)
        standard = (work / "out" / "CODING_STANDARD.md").read_text()
        self.assertIn("| c | STR-02 How deep is inheritance? | C has no inheritance. |", standard)
        outline = (work / "plan" / "outline" / "a.txt").read_text()
        self.assertIn("static helper_value(rawValue)", outline)


STORE_CMAKE = """cmake_minimum_required(VERSION 3.24)
project(Store C)
set(ZLIB_TAG v1.3.1)
set(JSONC_TAG "" CACHE STRING "tag of json-c, given when the build is configured")
include(FetchContent)
FetchContent_Declare(
  zlib
  GIT_REPOSITORY https://github.com/madler/zlib.git
  GIT_TAG ${ZLIB_TAG})
FetchContent_Declare(cjson URL https://example.com/cjson/archive/master.zip)
FetchContent_Declare(sqlite URL https://example.com/sqlite-3450000.tar.gz URL_HASH SHA256=0123abcd)
FetchContent_Declare(jsonc GIT_REPOSITORY https://example.com/json-c.git GIT_TAG ${JSONC_TAG})
CPMAddPackage("gh:fmtlib/fmt#10.2.1")
find_package(Threads REQUIRED)
find_package(OpenSSL 3.0 REQUIRED)
find_package(store CONFIG)
pkg_check_modules(UV REQUIRED IMPORTED_TARGET libuv>=1.40 libcurl)
# FetchContent_Declare(commented GIT_REPOSITORY https://example.com/c.git GIT_TAG main)
#[[ find_package(Hidden) ]]
"""
STORE_MESON = """project('store', 'c')
glib_req = '>= 2.80.0'
glib_dep = dependency('glib-2.0', version: glib_req)
ffi_dep = dependency('libffi', version: ['>=3.0', '<4'])
z_dep = dependency('zlib', version: '1.3.1')
cairo_dep = dependency('cairo', required: false)  # dependency('commented')
thread_dep = dependency('threads')
py_dep = python.dependency()
store_dep = declare_dependency(link_with: store_lib)
"""
STORE_WRAPS = {
    "subprojects/zlib.wrap": "[wrap-file]\ndirectory = zlib-1.3.1\nsource_url = https://example.com/zlib-1.3.1.tar.gz\n"
    "source_hash = 9a93b2b7dfdac77ceba5a558a580e74667dd6fede4585b91eefb60f03b72df23\n\n[provide]\nzlib = zlib_dep\n",
    "subprojects/glib.wrap": "[wrap-git]\ndirectory=glib\nurl=https://example.com/glib.git\nrevision=main\ndepth=1\n",
    "subprojects/libffi.wrap": "[wrap-git]\nurl=https://example.com/libffi.git\n"
    "revision=22811c3f0e69908894d2bd724f572b32667f2141\n",
    "subprojects/cairo.wrap": "[wrap-redirect]\nfilename = glib/subprojects/cairo.wrap\n",
}
STORE_CONANFILE_PY = """from conan import ConanFile


class Store(ConanFile):
    requires = "zlib/1.3.1", "openssl/[>=3 <4]"

    def requirements(self):
        self.requires("fmt/10.2.1")
        self.requires(f"boost/{self.version}")
        self.tool_requires("cmake/[>=3.25]")
        raise SystemExit("never run")
"""
STORE_VCPKG = """{
  "name": "store",
  "builtin-baseline": "0123456789abcdef0123456789abcdef01234567",
  "dependencies": [
    "zlib",
    { "name": "fmt", "version>=": "10.1.0" },
    "sqlite3"
  ],
  "overrides": [
    { "name": "sqlite3", "version": "3.45.0" }
  ]
}
"""
STORE_WORKSPACE = """load("@bazel_tools//tools/build_defs/repo:http.bzl", "http_archive")
http_archive(
    name = "sqlite",
    urls = ["https://example.com/sqlite-3450000.tar.gz"],
    sha256 = "0123abcd",
)
git_repository(name = "cjson", remote = "https://example.com/cjson.git", branch = "master")
git_repository(name = "yaml", remote = "https://example.com/yaml.git", tag = "0.2.5")
"""
STORE_MODULE_BAZEL = """module(name = "store", version = "1.0")
bazel_dep(name = "zlib", version = "1.3.1")
bazel_dep(name = "fmt", version = "")
bazel_dep(name = "local", version = "0.1")
local_path_override(module_name = "local", path = "../local")
"""
STORE_CONFIGURE = """AC_INIT([store], [1.0])
GLIB_REQUIRED=2.40.0
PKG_CHECK_MODULES([GLIB], [glib-2.0 >= $GLIB_REQUIRED gio-2.0])
PKG_CHECK_MODULES([SSL], [openssl = 3.0.13])
PKG_CHECK_EXISTS([libuv >= $UNKNOWN], [have_uv=yes])
"""


class CBuildTest(Tmp):
    def pins(self, files, paths=("src/store.c",)):
        """Write a repo with the given files and return its DEP-05 answers, checking each anchor is on its line."""
        self.write_repo({"src/store.c": STORE_C, "src/store.h": STORE_H, **files})
        answers = lang_c.repo_answers(self.tmp / "repo", list(paths))
        for path, _, _, line, anchor in answers:
            self.assertIn(anchor, (self.tmp / "repo" / path).read_text().splitlines()[line - 1])
        return sorted(answers)

    def test_how_one_reference_pins(self):
        self.assertEqual(cbuild.git_ref("v1.3.1"), "exact")
        self.assertEqual(cbuild.git_ref("53e6bc978d5011f22d0a27cca49a94b19816ca7d"), "exact")
        self.assertEqual(cbuild.git_ref("refs/tags/release-2.0"), "exact")
        for branch in ("main", "meson", "HEAD", "", "1.x", "v2-stable", "refs/heads/v1.0", "release-1.2-branch"):
            self.assertEqual(cbuild.git_ref(branch), "unpinned", branch)
        self.assertEqual(cbuild.url_pin("https://example.com/zlib-1.3.1.tar.gz"), "exact")
        self.assertEqual(cbuild.url_pin("https://github.com/a/b/archive/refs/heads/main.zip"), "unpinned")
        self.assertEqual(cbuild.url_pin("https://github.com/a/b/releases/latest/download/b.tar.gz"), "unpinned")
        # a digit in the host names no version
        self.assertEqual(cbuild.url_pin("https://s3.example.com/b.tar.gz"), "unpinned")
        self.assertEqual(cbuild.cpm_uri("gh:nlohmann/json@3.11.3"), "exact")
        self.assertEqual(cbuild.cpm_uri("gh:fmtlib/fmt#master"), "unpinned")
        self.assertEqual(cbuild.constraints_pin(["1.3.1"]), "exact")
        self.assertEqual(cbuild.constraints_pin(["==1.3.1"]), "exact")
        self.assertEqual(cbuild.constraints_pin([">=3.0", "<4"]), "range")
        self.assertEqual(cbuild.constraints_pin([]), "unpinned")
        self.assertEqual(cbuild.conan_reference("zlib/1.3.1@user/stable#a1b2"), "exact")
        self.assertEqual(cbuild.conan_reference("fmt/[~10]"), "range")
        self.assertIsNone(cbuild.conan_reference("CMakeDeps"))

    def test_cmake_declarations_are_read_with_their_variables(self):
        commands = cbuild.cmake_commands(STORE_CMAKE)
        pins = cbuild.cmake_pins(commands, cbuild.cmake_variables(commands), {"store"})
        self.assertEqual(
            pins,
            [
                ("exact", 7, "zlib"),  # the tag comes from ZLIB_TAG
                ("unpinned", 10, "cjson"),  # an archive of the master branch
                ("exact", 11, "sqlite"),  # the download is checked against a hash
                # json-c's tag is left empty for the builder to give, Threads is the toolchain's,
                # and store is the project itself: none of them says a version
                ("exact", 13, "gh:fmtlib/fmt#10.2.1"),
                ("range", 15, "OpenSSL"),
                ("range", 17, "libuv"),
                ("unpinned", 17, "libcurl"),
            ],
        )
        self.assertEqual(self.pins({"CMakeLists.txt": STORE_CMAKE}), [
            ("CMakeLists.txt", "DEP-05", "exact", 7, "zlib"),
            ("CMakeLists.txt", "DEP-05", "range", 15, "OpenSSL"),
            ("CMakeLists.txt", "DEP-05", "unpinned", 10, "cjson"),
        ])

    def test_a_cmake_variable_set_two_ways_says_nothing(self):
        text = (
            'set(TAG v1.0)\nif(NEW)\n  set(TAG v2.0)\nendif()\nset(LIST a b)\nset(ONE "${BASE}-1.0")\nset(BASE v3)\n'
            "FetchContent_Declare(a GIT_REPOSITORY https://example.com/a.git GIT_TAG ${TAG})\n"
            "FetchContent_Declare(b GIT_REPOSITORY https://example.com/b.git GIT_TAG ${LIST})\n"
            "FetchContent_Declare(c GIT_REPOSITORY https://example.com/c.git GIT_TAG ${ONE})\n"
            "FetchContent_Declare(d GIT_REPOSITORY https://example.com/d.git GIT_TAG $ENV{D_TAG})\n"
            "FetchContent_Declare(e GIT_REPOSITORY https://example.com/e.git)\n"
            "FetchContent_Declare(f ${F_ARGUMENTS})\n"
        )
        commands = cbuild.cmake_commands(text)
        variables = cbuild.cmake_variables(commands)
        self.assertEqual(variables, {"ONE": "${BASE}-1.0", "BASE": "v3"})
        # c's tag is known through two variables; e follows its default branch
        self.assertEqual(cbuild.cmake_pins(commands, variables, set()), [("exact", 10, "c"), ("unpinned", 12, "e")])

    def test_meson_dependencies_and_wraps(self):
        answers = self.pins({"meson.build": STORE_MESON, **STORE_WRAPS})
        self.assertEqual(
            answers,
            [
                ("meson.build", "DEP-05", "exact", 5, "zlib"),
                ("meson.build", "DEP-05", "range", 3, "glib-2.0"),  # the version comes from glib_req
                ("meson.build", "DEP-05", "unpinned", 6, "cairo"),
                ("subprojects/glib.wrap", "DEP-05", "unpinned", 4, "main"),
                ("subprojects/libffi.wrap", "DEP-05", "exact", 3, "22811c3f0e69908894d2bd724f572b32667f2141"),
                ("subprojects/zlib.wrap", "DEP-05", "exact", 4, "source_hash"),
            ],
        )
        # threads is the toolchain's, python.dependency() is a method and declare_dependency() names the
        # project's own library: four dependencies are pinned in meson.build, two of them by range
        pins = cbuild.meson_pins(STORE_MESON, cbuild.meson_variables([STORE_MESON]))
        self.assertEqual([pin[2] for pin in pins], ["glib-2.0", "libffi", "zlib", "cairo"])

    def test_conan_vcpkg_bazel_autoconf_and_submodules(self):
        conan_text = (
            "[requires]\nzlib/1.3.1\nfmt/[>=10 <11]\n\n[generators]\nCMakeDeps\n\n[tool_requires]\ncmake/3.27.0\n"
        )
        self.assertEqual(cbuild.conan_text_pins(conan_text), [("exact", 2, "zlib"), ("range", 3, "fmt"),
                                                              ("exact", 9, "cmake")])
        # read as a syntax tree, never run; the f-string's version is not known
        self.assertEqual(cbuild.conan_python_pins(STORE_CONANFILE_PY), [
            ("exact", 5, "zlib"), ("range", 5, "openssl"), ("exact", 8, "fmt"), ("range", 10, "cmake"),
        ])
        self.assertEqual(cbuild.conan_python_pins("def broken(:\n"), [])
        self.assertEqual(cbuild.vcpkg_pins(STORE_VCPKG, None), [
            ("exact", 5, "zlib"), ("range", 6, "fmt"), ("exact", 7, "sqlite3"),
        ])
        self.assertEqual(cbuild.vcpkg_pins('{"dependencies": ["zlib"]}', None), [("unpinned", 1, "zlib")])
        configuration = '{"default-registry": {"kind": "git", "baseline": "0123456789abcdef"}}'
        self.assertEqual(cbuild.vcpkg_pins('{"dependencies": ["zlib"]}', configuration), [("exact", 1, "zlib")])
        self.assertEqual(cbuild.vcpkg_pins("{not json", None), [])
        self.assertEqual(cbuild.bazel_pins(STORE_MODULE_BAZEL), [("exact", 2, "zlib"), ("unpinned", 3, "fmt")])
        self.assertEqual(cbuild.bazel_pins(STORE_WORKSPACE), [
            ("exact", 3, "sqlite"), ("unpinned", 7, "cjson"), ("exact", 8, "yaml"),
        ])
        self.assertEqual(cbuild.autoconf_pins(STORE_CONFIGURE), [
            ("range", 3, "glib-2.0"), ("unpinned", 3, "gio-2.0"), ("exact", 4, "openssl"),
        ])
        gitmodules = '[submodule "third_party/zlib"]\n\tpath = third_party/zlib\n\turl = https://example.com/zlib.git\n'
        answers = self.pins({
            "conanfile.txt": conan_text, "src/vcpkg.json": STORE_VCPKG, "MODULE.bazel": STORE_MODULE_BAZEL,
            "configure.ac": STORE_CONFIGURE, ".gitmodules": gitmodules, "src/conanfile.py": STORE_CONANFILE_PY,
        })
        self.assertEqual([answer[0] for answer in answers], [
            ".gitmodules", "MODULE.bazel", "MODULE.bazel", "conanfile.txt", "conanfile.txt", "configure.ac",
            "configure.ac", "configure.ac", "src/conanfile.py", "src/conanfile.py", "src/vcpkg.json",
            "src/vcpkg.json",
        ])

    def test_only_the_build_files_of_the_code_are_read(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "deps.cmake").write_text("find_package(Secret 1.0)\n")
        self.write_repo({
            "CMakeLists.txt": "find_package(ZLIB 1.2)\n",
            "src/store.c": STORE_C,
            "src/CMakeLists.txt": "find_package(OpenSSL)\n",
            "cmake/deps.cmake": 'CPMAddPackage("gh:fmtlib/fmt#10.2.1")\n',
            "cmake/modules/FindUV.cmake": "pkg_check_modules(PC_UV QUIET libuv)\n",
            "cmake/StoreConfig.cmake": "find_dependency(ZLIB)\nfind_package(Other)\n",
            "vendor/zlib/CMakeLists.txt": "find_package(Vendored)\n",
            "vendor/zlib/zlib.c": "int zlib;\n",
            "tools/meson.build": "dependency('tool')\n",
            "tools/subprojects/tool.wrap": "[wrap-git]\nrevision=main\n",
        })
        (self.tmp / "repo" / "src" / "CMake").symlink_to(outside, target_is_directory=True)
        found = cbuild.build_files(self.tmp / "repo", {"src"})
        # the find module and the package configuration search for a library; they require none.
        # The vendored copy and the tools are not where the code is, and a linked folder is not entered.
        self.assertEqual(found, ["CMakeLists.txt", "cmake/deps.cmake", "src/CMakeLists.txt"])

    def test_cpp_reads_the_same_build_files(self):
        self.write_repo({"CMakeLists.txt": STORE_CMAKE, "src/store.cpp": "int main() { return 0; }\n"})
        expected = lang_c.repo_answers(self.tmp / "repo", ["src/store.cpp"])
        self.assertTrue(expected)
        self.assertEqual(repo_answers("cpp", self.tmp / "repo", ["src/store.cpp"]), expected)
        self.assertEqual(lang_cpp.repo_answers(self.tmp / "repo", ["src/store.cpp"]), expected)

    def test_pinning_is_read_from_the_build_files_and_not_asked_of_the_model(self):
        config = self.write_repo({**STORE_REPO, "CMakeLists.txt": "project(Store C)\nfind_package(ZLIB 1.2.13)\n"})
        self.assertEqual(main(["--config", config, "run-all", "--no-checkpoints"]), 0)
        work = self.tmp / "stdx-work"
        pinned = [a for a in read_jsonl(work / "metrics" / "a.answers.jsonl") if a["qid"] == "DEP-05"]
        self.assertEqual([(a["path"], a["lang"], a["option"], a["line"]) for a in pinned],
                         [("CMakeLists.txt", "c", "range", 2)])
        self.assertFalse([call for call in read_jsonl(work / "plan" / "calls.jsonl") if "DEP-05" in call["qids"]])
        entry = json.loads((work / "tallies" / "tallies.json").read_text())["languages"]["c"]["DEP-05"]
        self.assertEqual((entry["standing"], entry["winner"]), ("consensus", "range"))


class CommentsTest(unittest.TestCase):
    def test_comments_come_with_their_lines(self):
        text = "int a;\n/** Adds.\n *  Twice. */\nint add(int x); // tail\n"
        self.assertEqual(
            [(kind, first, last) for kind, first, last, _ in comments(text, "c")],
            [("doc", 2, 3), ("comment", 4, 4)],
        )



ORDERS_HPP = """#pragma once
#include <string>
#include <vector>

namespace shop {
constexpr int kMaxOrders = 64;
#define ORDERS_LIMIT 8

// An order book keeps the open orders of one market.
class OrderBook : public Book {
 public:
  explicit OrderBook(int capacity);
  ~OrderBook() override;
  // Adds an order and returns its id.
  int addOrder(const std::string& name);
  int orderCount() const;
  void Reset() override;
  bool operator==(const OrderBook& other) const;

 private:
  int count_ = 0;
  std::vector<std::string> names_;
  int m_capacity;
  static constexpr int kGrowth = 2;
};

namespace detail {
int growthFor(int size);
}
}  // namespace shop
"""

ORDERS_CC = """#include "orders.hpp"

#include <algorithm>

namespace shop {
namespace {
int clampSize(int size) { int boundedSize = std::min(size, kMaxOrders); return boundedSize; }
}  // namespace

OrderBook::OrderBook(int capacity) : m_capacity(capacity) {}

int OrderBook::addOrder(const std::string& name) {
  names_.push_back(name);
  int orderId = count_++;
  return orderId;
}

int OrderBook::orderCount() const { return count_; }

// Returns a book with room for size orders.
OrderBook makeBook(int size) { return OrderBook(clampSize(size)); }

int undocumentedHelper(int size) { return size; }
}  // namespace shop
"""

CPP_REPO = {"src/orders.hpp": ORDERS_HPP, "src/orders.cc": ORDERS_CC}


class CppMeasureTest(Tmp):
    def options(self, text, path, context=None):
        found = {}
        for qid, option, line, anchor in lang_cpp.measure(text, path, context)["answers"]:
            found.setdefault(qid, {})[option] = (line, anchor)
        return found

    def context(self):
        """Write the orders repo and return what its files tell each other."""
        self.write_repo(CPP_REPO)
        return lang_cpp.repo_context(self.tmp / "repo", [(path, "cpp") for path in CPP_REPO])

    def test_names_the_author_chose_are_judged(self):
        found = self.options(ORDERS_HPP, "src/orders.hpp")
        # Reset overrides a base's method and names nothing of the author's; constructors and operators neither
        self.assertEqual(found["NAM-01"], {"camelCase": (15, "addOrder")})
        self.assertEqual(found["NAM-03"], {"PascalCase": (10, "OrderBook")})
        self.assertEqual(found["NAM-04"], {"kPascalCase": (6, "kMaxOrders"), "UPPER_SNAKE": (7, "ORDERS_LIMIT")})
        # count_ and names_ carry a marker; m_capacity another
        self.assertEqual(found["NAM-08"], {"other_marker": (21, "count_")})

    def test_locals_and_the_unnamed_namespace(self):
        found = self.options(ORDERS_CC, "src/orders.cc")
        self.assertEqual(found["NAM-02"], {"camelCase": (7, "boundedSize")})
        self.assertEqual(found["NAM-01"], {"camelCase": (7, "clampSize")})

    def test_documentation_is_looked_for_in_the_header_of_a_method(self):
        context = self.context()
        self.assertEqual(context["public"], {"OrderBook::OrderBook", "OrderBook::addOrder", "OrderBook::orderCount"})
        self.assertEqual(context["documented"], {"OrderBook::addOrder"})
        header = self.options(ORDERS_HPP, "src/orders.hpp", context)
        self.assertEqual(header["DOC-01"], {"some": (15, "addOrder")})  # growthFor is in a detail namespace
        source = self.options(ORDERS_CC, "src/orders.cc", context)
        # addOrder through the header, makeBook at its definition; clampSize is internal to the file
        self.assertEqual(source["DOC-01"], {"some": (12, "addOrder")})

    def test_function_lengths_symbols_and_includes(self):
        measured = lang_cpp.measure(ORDERS_CC, "src/orders.cc")
        self.assertEqual(measured["function_lines"], [1, 1, 5, 1, 1, 1])
        self.assertIn("OrderBook::addOrder(name)", measured["symbols"])
        self.assertEqual(measured["imports"], ['"orders.hpp"', "<algorithm>"])
        header = lang_cpp.measure(ORDERS_HPP, "src/orders.hpp")
        self.assertEqual(header["symbols"][:2], ["class OrderBook : Book", "OrderBook::OrderBook(capacity)"])
        self.assertNotIn("OrderBook::count_", " ".join(header["symbols"]))
        self.assertIsNone(lang_cpp.measure("int broken(int a {\n", "broken.cc"))

    def test_a_large_file_is_cut_at_declarations(self):
        text = "#include <vector>\n\nnamespace shop {\n" + "".join(
            f"// step{i} explains itself.\nint step{i}(int n) {{\n" + "  n += 1;\n" * 6 + "  return n;\n}\n"
            for i in range(12)
        ) + "}  // namespace shop\n"
        lines = text.splitlines()
        header_end, spans = lang_cpp.chunk(text, 150)
        self.assertEqual(lines[header_end - 1], "#include <vector>")
        self.assertGreater(len(spans), 3)
        for first, _ in spans[1:]:
            self.assertRegex(lines[first - 1], r"^// step\d+ explains itself\.$")

    def test_a_source_file_and_its_header_are_one_module(self):
        files = {
            "src/orders.cc": '#include "orders.hpp"\n#include "stock.h"\n',
            "src/orders.hpp": "",
            "src/stock.cc": '#include "stock.h"\n#include "orders.hpp"\n',
            "src/stock.h": "",
            "src/stock_internal.h": '#include "stock.h"\n',
            "src/main.cpp": '#include "orders.hpp"\n#include <vector>\n',
        }
        names = lang_c.module_names(sorted(files), lang_cpp.SOURCE_ENDINGS, lang_cpp.HEADER_ENDINGS)
        self.assertEqual(names["src/orders.hpp"], "src/orders.{cc,hpp}")
        self.assertEqual(names["src/stock_internal.h"], "src/stock.{cc,h}")
        imports = {path: lang_cpp.measure(text, path)["imports"] for path, text in files.items()}
        edges, cycles = lang_cpp.repo_graph(self.tmp, imports)
        self.assertEqual(edges["src/main.cpp"], {"src/orders.{cc,hpp}"})
        self.assertEqual(cycles, [["src/orders.{cc,hpp}", "src/stock.{cc,h}"]])

    def test_a_cpp_repo_is_measured_by_script(self):
        config = self.write_repo(CPP_REPO)
        self.assertEqual(main(["--config", config, "run-all", "--no-checkpoints"]), 0)
        work = self.tmp / "stdx-work"
        script = [a for a in read_jsonl(work / "metrics" / "a.answers.jsonl") if a["lang"] == "cpp"]
        self.assertLessEqual({"NAM-01", "NAM-02", "NAM-03", "NAM-04", "NAM-08", "DOC-01"}, {a["qid"] for a in script})
        asked = {q for call in read_jsonl(work / "plan" / "calls.jsonl") if call["lang"] == "cpp" for q in call["qids"]}
        self.assertFalse(asked & {"NAM-01", "NAM-02", "NAM-03", "NAM-04", "NAM-08", "DOC-01", "TYP-01"})
        self.assertTrue(asked)
        outline = (work / "plan" / "outline" / "a.txt").read_text()
        self.assertIn("OrderBook::addOrder(name)", outline)



IDIOMS_HPP = """#ifndef SHAPES_H_
#define SHAPES_H_
#include <memory>
#include <stdio.h>
#include <cstring>
#include <thread>

using namespace std;

#define MAX_SHAPES 8
constexpr int kSides = 4;
typedef int Count;
using Size = unsigned long;
enum Color { kRed, kBlue };
enum class Mode { kFill, kLine };

class Shape {
 public:
  virtual ~Shape();
  virtual double Area() const = 0;
  virtual void Draw();
};

class Square : public Shape {
 public:
  explicit Square(double side);
  Square(int side, int scale = 1);
  Square(const Square& other);
  double Area() const override;
  void Draw();
  double side() { return side_; }
  bool is_filled() const { return m_filled; }
  double& slot() { return side_; }

 private:
  double side_;
  bool m_filled;
};

class Tile final : public Square {
  double Area() const final;
};

#endif  // SHAPES_H_
"""

IDIOMS_CC = """#include "shapes.h"

#include <cassert>

namespace {
int Clamp(int value) { return value < 0 ? 0 : value; }
}  // namespace

static int Twice(int value) { return value * 2; }

int Loose(int value) { return value; }

int g_drawn = 0;

void Square::Draw() {
  auto copy = std::make_unique<Square>(1.0);
  std::unique_ptr<Square> held(new Square(2.0));
  Square* raw = new Square(3.0);
  delete raw;
  char name[8];
  strcpy(name, "sq");
  int whole = (int)side_ + static_cast<int>(side_);
  const char* text = (const char *)name;
  (void)text;
  if (raw == NULL || held == nullptr) {
    return;
  }
  try {
    g_drawn += Clamp(whole) + Twice(whole) + Loose(whole) + Shared(whole);
  } catch (const std::bad_alloc&) {
    throw;
  } catch (const std::exception& error) {
  }
  std::thread worker([] {});
  assert(whole >= 0);
}

int Shared(int value) { return value; }
"""

IDIOMS_TEST_CC = """#include "gtest/gtest.h"
#include "shapes.h"

// TODO(ana): cover tiles
TEST(SquareTest, HasFourSides) {
  EXPECT_EQ(kSides, 4);
}
"""

SHAPES_REPO = {
    "src/shapes.h": IDIOMS_HPP,
    "src/shapes.cc": IDIOMS_CC,
    "src/report.cc": "int Shared(int value);\nint Report() { return Shared(1); }\n",
    "tests/test_util.h": "#pragma once\n#include <gtest/gtest.h>\n",
    "tests/shapes_test.cc": IDIOMS_TEST_CC,
    "tests/tile_test.cc": '#include "test_util.h"\nTEST(TileTest, Draws) { EXPECT_TRUE(true); }\n',
}


class CppPackTest(Tmp):
    def options(self, text, path, context=None):
        found = {}
        for qid, option, line, anchor in lang_cpp.measure(text, path, context)["answers"]:
            found.setdefault(qid, {})[option] = (line, anchor)
        return found

    def context(self):
        """Write the shapes repo and return what its files tell each other."""
        self.write_repo(SHAPES_REPO)
        return lang_cpp.repo_context(self.tmp / "repo", [(path, "cpp") for path in SHAPES_REPO])

    def test_a_header_is_read_for_its_classes_and_declarations(self):
        found = self.options(IDIOMS_HPP, "src/shapes.h")
        self.assertEqual(found["CPP-01"], {"ifndef_guard": (1, "#ifndef SHAPES_H_")})
        self.assertEqual(found["CPP-02"], {"in_headers": (8, "namespace std")})
        # Draw overrides Shape::Draw without saying so; Tile's Area says final
        self.assertEqual(found["CPP-04"], {"marked": (29, "Area"), "not_marked": (30, "Draw")})
        # the copy constructor converts nothing; 'Square(int side, int scale = 1)' takes one argument
        self.assertEqual(found["CPP-05"], {"explicit": (26, "Square"), "implicit": (27, "Square")})
        self.assertEqual(found["CPP-06"], {"plain_enum": (14, "Color"), "enum_class": (15, "Mode")})
        self.assertEqual(found["CPP-10"], {"typedef": (12, "Count"), "using": (13, "Size")})
        # slot hands out a reference that changes the square, and is no accessor
        self.assertEqual(found["CPP-12"], {"not_const": (31, "side"), "const": (32, "is_filled")})
        self.assertEqual(found["CPP-13"], {"c_names": (4, "stdio.h"), "cpp_names": (5, "cstring")})
        self.assertEqual(found["CPP-15"], {"define_macros": (10, "MAX_SHAPES"), "constexpr_or_const": (11, "kSides")})
        self.assertEqual(
            found["STR-02"], {"none": (17, "Shape"), "one_level": (24, "Square"), "two_or_more": (40, "Tile")}
        )
        self.assertEqual(found["NAM-07"], {"not_prefixed": (37, "m_filled")})  # judged as 'filled'
        self.assertEqual(found["TYP-10"], {"threads": (6, "thread")})

    def test_a_source_file_is_read_for_what_its_bodies_do(self):
        found = self.options(IDIOMS_CC, "src/shapes.cc")
        self.assertEqual(found["CPP-02"], {"not_used": (0, "")})
        # 'held(new Square(2.0))' hands the new square to a smart pointer
        self.assertEqual(found["CPP-03"], {"smart_pointers": (16, "make_unique"), "new_and_delete": (18, "new")})
        self.assertEqual(found["CPP-07"], {"anonymous_namespace": (6, "Clamp"), "static": (9, "Twice")})
        self.assertEqual(found["CPP-08"], {"NULL": (25, "NULL"), "nullptr": (25, "nullptr")})
        self.assertEqual(found["CPP-09"], {"c_style_casts": (22, "("), "named_casts": (22, "static_cast")})
        self.assertEqual(found["CPP-14"], {"unbounded": (21, "strcpy")})
        self.assertEqual(found["ERR-02"], {"specific_types": (30, "catch"), "catch_all": (32, "catch")})
        self.assertEqual(found["ERR-08"], {"used": (35, "assert")})
        self.assertEqual(found["STR-01"], {"free_functions": (6, "Clamp"), "classes": (15, "Draw")})
        self.assertEqual(found["TYP-02"], {"present": (13, "g_drawn")})
        self.assertEqual(found["TYP-10"], {"threads": (34, "thread")})

    def test_what_the_repo_declares_decides_what_is_internal(self):
        context = self.context()
        self.assertEqual(context["declared"]["Shared"], {"src/report.cc"})
        self.assertEqual(context["classes"]["Square"], (["Shape"], {"Area"}))
        found = self.options(IDIOMS_CC, "src/shapes.cc", context)
        # report.cc declares Shared, so only Loose is used by its own file alone and not kept internal
        expected = {"anonymous_namespace": (6, "Clamp"), "static": (9, "Twice"), "not_internal": (11, "Loose")}
        self.assertEqual(found["CPP-07"], expected)
        derived = "#include \"shapes.h\"\nclass Disc : public Shape {\n  void Draw();\n};\n"
        self.assertEqual(self.options(derived, "src/disc.h", context)["CPP-04"], {"not_marked": (3, "Draw")})
        self.assertNotIn("CPP-04", self.options(derived, "src/disc.h"))  # Shape is not known without the repo

    def test_a_test_file_answers_only_the_questions_about_tests_and_comments(self):
        found = self.options(IDIOMS_TEST_CC, "tests/shapes_test.cc")
        self.assertEqual(found["CPP-11"], {"googletest": (1, "gtest/gtest.h")})
        self.assertEqual(found["DOC-07"], {"with_owner_or_ticket": (4, "TODO(ana): cover tiles")})
        self.assertFalse({"CPP-03", "CPP-09", "STR-01", "ERR-08", "TYP-02"} & set(found))
        context = self.context()
        through = self.options(SHAPES_REPO["tests/tile_test.cc"], "tests/tile_test.cc", context)
        self.assertEqual(through["CPP-11"], {"googletest": (0, "")})  # through test_util.h
        fixture = self.options("TEST_F(TileTest, Draws) {\n  EXPECT_TRUE(true);\n}\n", "tests/fixture_test.cc")
        self.assertEqual(fixture["CPP-11"], {"googletest": (1, "TEST_F")})
        plain = self.options("int main() { return 0; }\n", "tests/plain_test.cc")
        self.assertEqual(plain["CPP-11"], {"own_macros_or_assert": (0, "")})

    def test_what_is_not_a_cast_an_owner_or_an_override(self):
        text = (
            "class Base { public: virtual void Run(); };\n"
            "void Use(Base* base, int n) {\n"
            "  size_t size = sizeof(int) * (n);\n"
            "  auto call = [](int) { return 0; };\n"
            "  if (n) Use(base, (n));\n"
            "  char* place = new (buffer) char[4];\n"
            "  void* plain = ::operator new(8);\n"
            "  Base* nothrow = new (std::nothrow) Base;\n"
            "}\n"
            "struct Data { int count; };\n"
            "class Holder { Holder(const Holder&) = delete; Holder(Holder&&); Holder(std::initializer_list<int>); };\n"
        )
        found = self.options(text, "src/use.cc")
        self.assertNotIn("CPP-09", found)  # sizeof, a lambda's parameters and brackets around a value
        self.assertEqual(found["CPP-03"], {"new_and_delete": (8, "new")})  # placement new builds in owned memory
        self.assertNotIn("CPP-05", found)
        self.assertEqual(found["STR-02"], {"none": (1, "Base")})  # Data holds data; Holder has no base and no method

    def test_every_answer_cites_a_line_that_holds_its_anchor(self):
        context = self.context()
        for path in SHAPES_REPO:
            lines = SHAPES_REPO[path].splitlines()
            for qid, option, line, anchor in lang_cpp.measure(SHAPES_REPO[path], path, context)["answers"]:
                if line:
                    self.assertIn(anchor, lines[line - 1], (path, qid, option))

    def test_a_cpp_repo_asks_the_model_nothing_the_pack_answers(self):
        config = self.write_repo(SHAPES_REPO)
        self.assertEqual(main(["--config", config, "run-all", "--no-checkpoints"]), 0)
        self.assertEqual(main(["--config", config, "check"]), 0)
        work = self.tmp / "stdx-work"
        asked = {q for call in read_jsonl(work / "plan" / "calls.jsonl") if call["lang"] == "cpp" for q in call["qids"]}
        self.assertEqual({q for q in asked if q.startswith("CPP-")}, set())
        self.assertFalse({"STR-01", "STR-02", "ERR-02", "DOC-02", "TYP-06", "ERR-08", "TYP-02"} & asked)
        tallies = read_json(work / "tallies" / "tallies.json")["languages"]["cpp"]
        self.assertEqual((tallies["CPP-11"]["winner"], tallies["CPP-11"]["sources"]), ("googletest", ["script"]))
        self.assertEqual(tallies["CPP-01"]["standing"], "split")  # shapes.h has an #ifndef guard, test_util.h not
        self.assertIn("#### CPP-11", read_text(work / "out" / "CODING_STANDARD.md"))


if __name__ == "__main__":
    unittest.main()
