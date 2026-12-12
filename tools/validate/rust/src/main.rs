//! Prints what the Rust tokenizer in proc-macro2 sees in each Rust file named on standard input:
//! where every string and character literal and every lifetime starts and ends. The Python check
//! in tools/validate compares stdx's own reading of the same files with this output.
//!
//! Lines are `FILE <path> ok|error ...`, then `lit|life <line> <column> <end line> <end column>`,
//! with 1-based lines and 0-based columns counted in characters.
use proc_macro2::{TokenStream, TokenTree};
use std::io::BufRead;

fn walk(stream: TokenStream, out: &mut Vec<String>, tick: &mut Option<(usize, usize)>) {
    for tree in stream {
        match tree {
            TokenTree::Group(group) => walk(group.stream(), out, tick),
            TokenTree::Literal(lit) => {
                let text = lit.to_string();
                let quoted = text.contains('"') || text.contains('\'');
                if quoted && !text.starts_with(|c: char| c.is_ascii_digit()) {
                    let (a, b) = (lit.span().start(), lit.span().end());
                    out.push(format!("lit {} {} {} {}", a.line, a.column, b.line, b.column));
                }
                *tick = None;
            }
            TokenTree::Punct(p) => {
                *tick = (p.as_char() == '\'').then(|| (p.span().start().line, p.span().start().column));
            }
            TokenTree::Ident(id) => {
                if let Some((line, column)) = tick.take() {
                    let b = id.span().end();
                    out.push(format!("life {} {} {} {}", line, column, b.line, b.column));
                }
            }
        }
    }
}

fn main() {
    for path in std::io::stdin().lock().lines().map_while(Result::ok) {
        let Ok(source) = std::fs::read_to_string(&path) else {
            println!("FILE {path} unreadable");
            continue;
        };
        match source.parse::<TokenStream>() {
            Ok(stream) => {
                let mut out = Vec::new();
                walk(stream, &mut out, &mut None);
                println!("FILE {path} ok {}", out.len());
                for row in out {
                    println!("{row}");
                }
            }
            Err(error) => println!("FILE {path} error {error}"),
        }
    }
}
