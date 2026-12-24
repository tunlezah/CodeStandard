// Command stdxvalidate prints what the Go toolchain itself sees in each Go file named on
// standard input. The Python checks in tools/validate compare stdx's own reading of the same
// files with this output.
//
//	go run . tokens   the byte spans of every comment, string and rune literal (go/scanner)
//	go run . decls    every top-level declaration, with names, lines and parameters (go/parser)
//
// It uses only the Go standard library and reads files; it runs nothing from them.
package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"go/ast"
	"go/parser"
	"go/scanner"
	"go/token"
	"os"
	"strconv"
)

type span struct {
	Kind  string `json:"kind"`
	Start int    `json:"start"`
	End   int    `json:"end"`
}

func spans(path string, src []byte) ([]span, int) {
	fset := token.NewFileSet()
	file := fset.AddFile(path, fset.Base(), len(src))
	var s scanner.Scanner
	bad := 0
	s.Init(file, src, func(token.Position, string) { bad++ }, scanner.ScanComments)
	out := []span{}
	for {
		pos, tok, lit := s.Scan()
		if tok == token.EOF {
			return out, bad
		}
		kind := map[token.Token]string{token.COMMENT: "comment", token.STRING: "string", token.CHAR: "char"}[tok]
		if kind != "" {
			start := file.Offset(pos)
			out = append(out, span{kind, start, start + sourceLength(src[start:], lit)})
		}
	}
}

// sourceLength returns how many bytes of src the literal lit covers. The scanner drops carriage
// returns from comments and raw strings, so in a file with Windows line ends lit can be shorter
// than the text it came from.
func sourceLength(src []byte, lit string) int {
	n := 0
	for i := 0; i < len(lit); n++ {
		if src[n] != '\r' || lit[i] == '\r' {
			i++
		}
	}
	for n < len(src) && src[n] == '\r' {
		n++ // a carriage return that ended a line comment belongs to it
	}
	return n
}

type function struct {
	Name         string   `json:"name"`
	Receiver     string   `json:"receiver"`
	ReceiverName string   `json:"receiver_name"`
	Params       []string `json:"params"`
	Results      []string `json:"results"`
	Line         int      `json:"line"`
	End          int      `json:"end"`
	Body         bool     `json:"body"`
	Doc          bool     `json:"doc"`
}

type typeDecl struct {
	Name    string   `json:"name"`
	Kind    string   `json:"kind"`
	Line    int      `json:"line"`
	Fields  []string `json:"fields"`
	Methods []string `json:"methods"`
	Doc     bool     `json:"doc"`
}

type value struct {
	Name string `json:"name"`
	Kind string `json:"kind"`
	Line int    `json:"line"`
}

type imported struct {
	Path  string `json:"path"`
	Alias string `json:"alias"`
	Line  int    `json:"line"`
}

// names lists the names in a field list; an entry with no name counts as one empty name.
func names(list *ast.FieldList) []string {
	out := []string{}
	if list == nil {
		return out
	}
	for _, field := range list.List {
		if len(field.Names) == 0 {
			out = append(out, "")
		}
		for _, name := range field.Names {
			out = append(out, name.Name)
		}
	}
	return out
}

func baseName(expr ast.Expr) string {
	switch t := expr.(type) {
	case *ast.StarExpr:
		return baseName(t.X)
	case *ast.IndexExpr:
		return baseName(t.X)
	case *ast.IndexListExpr:
		return baseName(t.X)
	case *ast.ParenExpr:
		return baseName(t.X)
	case *ast.SelectorExpr:
		return t.Sel.Name
	case *ast.Ident:
		return t.Name
	}
	return ""
}

func hasText(group *ast.CommentGroup) bool {
	return group != nil && group.Text() != ""
}

func decls(path string, src []byte) (map[string]any, error) {
	fset := token.NewFileSet()
	file, err := parser.ParseFile(fset, path, src, parser.ParseComments|parser.SkipObjectResolution)
	if err != nil {
		return nil, err
	}
	line := func(pos token.Pos) int { return fset.Position(pos).Line }
	functions, types, values, imports := []function{}, []typeDecl{}, []value{}, []imported{}
	for _, spec := range file.Imports {
		path, _ := strconv.Unquote(spec.Path.Value)
		alias := ""
		if spec.Name != nil {
			alias = spec.Name.Name
		}
		imports = append(imports, imported{path, alias, line(spec.Pos())})
	}
	for _, decl := range file.Decls {
		switch d := decl.(type) {
		case *ast.FuncDecl:
			f := function{Name: d.Name.Name, Line: line(d.Pos()), End: line(d.End()), Body: d.Body != nil,
				Doc: hasText(d.Doc), Params: names(d.Type.Params), Results: names(d.Type.Results)}
			if d.Recv != nil && len(d.Recv.List) > 0 {
				f.Receiver = baseName(d.Recv.List[0].Type)
				if len(d.Recv.List[0].Names) > 0 {
					f.ReceiverName = d.Recv.List[0].Names[0].Name
				}
			}
			functions = append(functions, f)
		case *ast.GenDecl:
			for _, spec := range d.Specs {
				switch s := spec.(type) {
				case *ast.TypeSpec:
					t := typeDecl{Name: s.Name.Name, Kind: "other", Line: line(s.Pos()),
						Doc: hasText(s.Doc) || (hasText(d.Doc) && !d.Lparen.IsValid()), Fields: []string{}, Methods: []string{}}
					switch body := s.Type.(type) {
					case *ast.StructType:
						t.Kind = "struct"
						for _, name := range names(body.Fields) {
							if name != "" {
								t.Fields = append(t.Fields, name)
							}
						}
					case *ast.InterfaceType:
						t.Kind = "interface"
						for _, field := range body.Methods.List {
							if _, ok := field.Type.(*ast.FuncType); ok {
								for _, name := range field.Names {
									t.Methods = append(t.Methods, name.Name)
								}
							}
						}
					}
					types = append(types, t)
				case *ast.ValueSpec:
					kind := "var"
					if d.Tok == token.CONST {
						kind = "const"
					}
					for _, name := range s.Names {
						values = append(values, value{name.Name, kind, line(name.Pos())})
					}
				}
			}
		}
	}
	return map[string]any{"path": path, "package": file.Name.Name, "imports": imports, "functions": functions,
		"types": types, "values": values}, nil
}

func main() {
	mode := "tokens"
	if len(os.Args) > 1 {
		mode = os.Args[1]
	}
	out := json.NewEncoder(os.Stdout)
	in := bufio.NewScanner(os.Stdin)
	for in.Scan() {
		path := in.Text()
		src, err := os.ReadFile(path)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			continue
		}
		if mode == "decls" {
			found, err := decls(path, src)
			if err != nil {
				out.Encode(map[string]any{"path": path, "error": err.Error()})
				continue
			}
			out.Encode(found)
			continue
		}
		found, bad := spans(path, src)
		out.Encode(map[string]any{"path": path, "errors": bad, "spans": found})
	}
}
