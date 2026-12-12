"""Reading C, C++, Go and Rust: the lexers that find comments and literals, and what is built on them."""

import csv
import shutil
import tempfile
import unittest
from pathlib import Path

from stdx import lang_go
from stdx.cli import main
from stdx.languages import masked_lines
from stdx.lexing import code_lines, comments, mask, tokens
from stdx.util import read_jsonl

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


class CommentsTest(unittest.TestCase):
    def test_comments_come_with_their_lines(self):
        text = "int a;\n/** Adds.\n *  Twice. */\nint add(int x); // tail\n"
        self.assertEqual(
            [(kind, first, last) for kind, first, last, _ in comments(text, "c")],
            [("doc", 2, 3), ("comment", 4, 4)],
        )


if __name__ == "__main__":
    unittest.main()
