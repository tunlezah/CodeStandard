// Command stdxvalidate prints what the Go toolchain itself sees in each Go file named on
// standard input: the byte spans of every comment, string and rune literal. The Python checks in
// tools/validate compare stdx's own reading of the same files with this output.
//
// It uses only the Go standard library and reads files; it runs nothing from them.
package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"go/scanner"
	"go/token"
	"os"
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
			out = append(out, span{kind, start, start + len(lit)})
		}
	}
}

func main() {
	out := json.NewEncoder(os.Stdout)
	in := bufio.NewScanner(os.Stdin)
	for in.Scan() {
		path := in.Text()
		src, err := os.ReadFile(path)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			continue
		}
		found, bad := spans(path, src)
		out.Encode(map[string]any{"path": path, "errors": bad, "spans": found})
	}
}
