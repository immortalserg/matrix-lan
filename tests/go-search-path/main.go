// Verifies that github.com/lib/pq, the driver used by the Go bridges, applies
// search_path from the connection URI. Usage: go run . "<postgres URI>" <schema>
package main

import (
	"database/sql"
	"fmt"
	"os"

	_ "github.com/lib/pq"
)

func main() {
	if len(os.Args) != 3 {
		fmt.Fprintln(os.Stderr, "usage: go run . URI SCHEMA")
		os.Exit(2)
	}
	db, err := sql.Open("postgres", os.Args[1])
	if err != nil {
		panic(err)
	}
	defer db.Close()
	var current string
	if err := db.QueryRow("SELECT current_schema()").Scan(&current); err != nil {
		panic(err)
	}
	if current != os.Args[2] {
		fmt.Fprintf(os.Stderr, "current_schema=%q, want %q\n", current, os.Args[2])
		os.Exit(1)
	}
	// An unqualified CREATE TABLE, as in a bridge migration, must land in the schema.
	if _, err := db.Exec("CREATE TABLE IF NOT EXISTS version (version INTEGER)"); err != nil {
		panic(err)
	}
	var found string
	if err := db.QueryRow(
		"SELECT table_schema FROM information_schema.tables WHERE table_name='version' AND table_schema=$1",
		os.Args[2]).Scan(&found); err != nil {
		fmt.Fprintf(os.Stderr, "version table is not in schema %q: %v\n", os.Args[2], err)
		os.Exit(1)
	}
	fmt.Printf("ok: %s\n", found)
}
