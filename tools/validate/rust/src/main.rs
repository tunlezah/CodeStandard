//! Prints what Rust's own tools see in each Rust file named on standard input. The Python checks
//! in tools/validate compare stdx's reading of the same files with this output.
//!
//!   stdxvalidate tokens   where every string and character literal and every lifetime starts and
//!                         ends, from the tokenizer in proc-macro2
//!   stdxvalidate decls    every function, type, constant, module, impl block and use path, with
//!                         names and lines, from the parser in syn
//!
//! Token lines are `FILE <path> ok|error ...`, then `lit|life <line> <column> <end line> <end
//! column>`, with 1-based lines and 0-based columns counted in characters. Declaration lines are
//! `FILE <path> ok|error ...`, then one tab-separated record per declaration.
use proc_macro2::{TokenStream, TokenTree};
use std::io::BufRead;
use syn::spanned::Spanned;
use syn::visit::{self, Visit};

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

fn has_attr(attrs: &[syn::Attribute], name: &str) -> bool {
    attrs.iter().any(|a| a.path().segments.last().is_some_and(|s| s.ident == name))
}

fn is_cfg_test(attrs: &[syn::Attribute]) -> bool {
    attrs.iter().any(|a| {
        let inside = a.meta.require_list().map(|l| l.tokens.to_string().replace(' ', "")).unwrap_or_default();
        a.path().is_ident("cfg") && inside.contains("test") && !inside.contains("not(test)")
    })
}

fn vis(v: &syn::Visibility) -> &'static str {
    match v {
        syn::Visibility::Public(_) => "pub",
        syn::Visibility::Restricted(_) => "restricted",
        syn::Visibility::Inherited => "private",
    }
}

fn last_segment(ty: &syn::Type) -> String {
    match ty {
        syn::Type::Path(p) => p.path.segments.last().map(|s| s.ident.to_string()).unwrap_or_default(),
        syn::Type::Reference(r) => last_segment(&r.elem),
        syn::Type::Paren(p) => last_segment(&p.elem),
        syn::Type::Group(g) => last_segment(&g.elem),
        _ => String::new(),
    }
}

/// The plain names a function binds in its parameter list, in order; `self` for a receiver.
fn params(sig: &syn::Signature) -> String {
    let mut names = Vec::new();
    for input in &sig.inputs {
        match input {
            syn::FnArg::Receiver(_) => names.push("self".to_string()),
            syn::FnArg::Typed(typed) => match &*typed.pat {
                syn::Pat::Ident(id) => names.push(id.ident.to_string()),
                _ => names.push("_".to_string()),
            },
        }
    }
    names.join(",")
}

struct Dump {
    out: Vec<String>,
    scope: Vec<String>,
    test_depth: usize,
}

impl Dump {
    fn function(&mut self, sig: &syn::Signature, attrs: &[syn::Attribute], v: &str, span: proc_macro2::Span, body: bool) {
        let test = has_attr(attrs, "test") || self.test_depth > 0;
        self.out.push(format!(
            "fn\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}",
            sig.ident,
            sig.fn_token.span().start().line,
            span.end().line,
            v,
            self.scope.last().cloned().unwrap_or_default(),
            params(sig),
            has_attr(attrs, "doc"),
            test,
            body
        ));
    }

    fn named(&mut self, kind: &str, name: &syn::Ident, attrs: &[syn::Attribute], v: &str, detail: String) {
        self.out.push(format!(
            "{}\t{}\t{}\t{}\t{}\t{}",
            kind,
            name,
            name.span().start().line,
            v,
            has_attr(attrs, "doc"),
            detail
        ));
    }
}

fn use_paths(tree: &syn::UseTree, prefix: &str, out: &mut Vec<String>) {
    let join = |name: String| if prefix.is_empty() { name } else { format!("{prefix}::{name}") };
    match tree {
        syn::UseTree::Path(p) => use_paths(&p.tree, &join(p.ident.to_string()), out),
        syn::UseTree::Name(n) if n.ident == "self" => out.push(prefix.to_string()),
        syn::UseTree::Name(n) => out.push(join(n.ident.to_string())),
        syn::UseTree::Rename(r) if r.ident == "self" => out.push(prefix.to_string()),
        syn::UseTree::Rename(r) => out.push(join(r.ident.to_string())),
        syn::UseTree::Glob(_) => out.push(join("*".to_string())),
        syn::UseTree::Group(g) => g.items.iter().for_each(|item| use_paths(item, prefix, out)),
    }
}

impl<'ast> Visit<'ast> for Dump {
    fn visit_item_fn(&mut self, node: &'ast syn::ItemFn) {
        self.function(&node.sig, &node.attrs, vis(&node.vis), node.span(), true);
        self.scope.push(format!("fn {}", node.sig.ident));
        let test = has_attr(&node.attrs, "test");
        self.test_depth += test as usize; // what is nested in a test function is test code too
        visit::visit_item_fn(self, node);
        self.test_depth -= test as usize;
        self.scope.pop();
    }

    fn visit_impl_item_fn(&mut self, node: &'ast syn::ImplItemFn) {
        self.function(&node.sig, &node.attrs, vis(&node.vis), node.span(), true);
        self.scope.push(format!("fn {}", node.sig.ident));
        let test = has_attr(&node.attrs, "test");
        self.test_depth += test as usize;
        visit::visit_impl_item_fn(self, node);
        self.test_depth -= test as usize;
        self.scope.pop();
    }

    fn visit_trait_item_fn(&mut self, node: &'ast syn::TraitItemFn) {
        self.function(&node.sig, &node.attrs, "private", node.span(), node.default.is_some());
        self.scope.push(format!("fn {}", node.sig.ident));
        visit::visit_trait_item_fn(self, node);
        self.scope.pop();
    }

    fn visit_foreign_item_fn(&mut self, node: &'ast syn::ForeignItemFn) {
        self.function(&node.sig, &node.attrs, vis(&node.vis), node.span(), false);
    }

    fn visit_item_struct(&mut self, node: &'ast syn::ItemStruct) {
        let fields: Vec<String> = node.fields.iter().filter_map(|f| f.ident.as_ref().map(|i| i.to_string())).collect();
        let derives = node.attrs.iter().filter(|a| a.path().is_ident("derive")).count();
        self.named("struct", &node.ident, &node.attrs, vis(&node.vis), format!("{}\t{}", fields.join(","), derives));
        visit::visit_item_struct(self, node);
    }

    fn visit_item_enum(&mut self, node: &'ast syn::ItemEnum) {
        let variants: Vec<String> = node.variants.iter().map(|v| v.ident.to_string()).collect();
        let derives = node.attrs.iter().filter(|a| a.path().is_ident("derive")).count();
        self.named("enum", &node.ident, &node.attrs, vis(&node.vis), format!("{}\t{}", variants.join(","), derives));
        visit::visit_item_enum(self, node);
    }

    fn visit_item_union(&mut self, node: &'ast syn::ItemUnion) {
        self.named("union", &node.ident, &node.attrs, vis(&node.vis), String::new());
        visit::visit_item_union(self, node);
    }

    fn visit_item_trait(&mut self, node: &'ast syn::ItemTrait) {
        self.named("trait", &node.ident, &node.attrs, vis(&node.vis), String::new());
        self.scope.push(format!("trait {}", node.ident));
        visit::visit_item_trait(self, node);
        self.scope.pop();
    }

    fn visit_item_type(&mut self, node: &'ast syn::ItemType) {
        self.named("type", &node.ident, &node.attrs, vis(&node.vis), String::new());
    }

    fn visit_item_const(&mut self, node: &'ast syn::ItemConst) {
        self.named("const", &node.ident, &node.attrs, vis(&node.vis), String::new());
        visit::visit_item_const(self, node);
    }

    fn visit_impl_item_const(&mut self, node: &'ast syn::ImplItemConst) {
        self.named("const", &node.ident, &node.attrs, vis(&node.vis), String::new());
        visit::visit_impl_item_const(self, node);
    }

    fn visit_trait_item_const(&mut self, node: &'ast syn::TraitItemConst) {
        self.named("const", &node.ident, &node.attrs, "private", String::new());
    }

    fn visit_item_static(&mut self, node: &'ast syn::ItemStatic) {
        self.named("static", &node.ident, &node.attrs, vis(&node.vis), String::new());
        visit::visit_item_static(self, node);
    }

    fn visit_item_mod(&mut self, node: &'ast syn::ItemMod) {
        let test = is_cfg_test(&node.attrs);
        self.named("mod", &node.ident, &node.attrs, vis(&node.vis), format!("{}\t{}", node.content.is_some(), test));
        self.scope.push(format!("mod {}", node.ident));
        self.test_depth += test as usize;
        visit::visit_item_mod(self, node);
        self.test_depth -= test as usize;
        self.scope.pop();
    }

    fn visit_item_impl(&mut self, node: &'ast syn::ItemImpl) {
        let of = node.trait_.as_ref().and_then(|(path, _)| path.segments.last().map(|s| s.ident.to_string()));
        let target = last_segment(&node.self_ty);
        self.out.push(format!(
            "impl\t{}\t{}\t{}",
            target,
            node.impl_token.span().start().line,
            of.clone().unwrap_or_default()
        ));
        self.scope.push(format!("impl {target}"));
        visit::visit_item_impl(self, node);
        self.scope.pop();
    }

    fn visit_item_use(&mut self, node: &'ast syn::ItemUse) {
        let mut paths = Vec::new();
        use_paths(&node.tree, "", &mut paths);
        for path in paths {
            self.out.push(format!("use\t{}\t{}", path, node.use_token.span().start().line));
        }
    }

    fn visit_item_macro(&mut self, node: &'ast syn::ItemMacro) {
        if let Some(name) = &node.ident {
            self.out.push(format!("macro\t{}\t{}", name, name.span().start().line));
        }
    }
}

fn main() {
    let mode = std::env::args().nth(1).unwrap_or_else(|| "tokens".to_string());
    for path in std::io::stdin().lock().lines().map_while(Result::ok) {
        let Ok(source) = std::fs::read_to_string(&path) else {
            println!("FILE {path} unreadable");
            continue;
        };
        if mode == "decls" {
            match syn::parse_file(&source) {
                Ok(file) => {
                    let mut dump = Dump { out: Vec::new(), scope: Vec::new(), test_depth: 0 };
                    let inner: Vec<String> = file
                        .attrs
                        .iter()
                        .filter(|a| !a.path().is_ident("doc"))
                        .map(|a| a.meta.to_token_stream_string())
                        .collect();
                    dump.visit_file(&file);
                    println!("FILE {path} ok {}", dump.out.len());
                    for attr in inner {
                        println!("crate_attr\t{attr}");
                    }
                    for row in dump.out {
                        println!("{row}");
                    }
                }
                Err(error) => println!("FILE {path} error {error}"),
            }
            continue;
        }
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

trait TokenText {
    fn to_token_stream_string(&self) -> String;
}

impl TokenText for syn::Meta {
    fn to_token_stream_string(&self) -> String {
        use syn::__private::ToTokens;
        self.to_token_stream().to_string().replace(' ', "")
    }
}
