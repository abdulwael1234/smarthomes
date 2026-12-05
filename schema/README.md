# schema/

Header-only copies of the six tables, plus the seed lexicon. No records, ever.

This folder exists because of a fact that is easy to miss: **the column
definitions live only in the CSV headers.** `sh_core.header()` reads them off
the file at runtime — there is no model class, no migration and no schema
declaration anywhere else in the code. The tools are a public repository and
the records are a private one, so a fresh clone has no `data/` at all; without
`schema/` it would have no column definitions either, and could not run.

```
python scripts/db.py init
```

creates `data/` from these templates, and never overwrites a file that already
exists.

## Adding or renaming a column

A column lives in two places, and has to be changed in both:

| File | Why |
|---|---|
| `schema/<table>.csv` | so a fresh checkout builds the new shape |
| `data/<table>.csv` | so the live database actually has the column |

Edit only `schema/` and the live database never hears about it. Edit only
`data/` and the next `db.py init` somewhere else builds the old shape.
`python scripts/db.py check` will not catch either mistake, because each file
is valid against its own header.

The edit itself is just the header row — add the column name to the end of it
in both files. Existing rows do not need padding: `rows()` reads a missing
field as blank, and the next write rewrites the whole table against the
header. Two cautions:

- **The first column is the id**, because `id_column()` is `header(table)[0]`.
  Never reorder it to the middle.
- **Renaming a column orphans what is under the old name.** The data stays in
  the file but nothing reads it. Rename in both files in the same sitting.

Then finish the job outside these files:

1. Describe the column in [SCHEMA.md](../SCHEMA.md) — that is where a person
   looks to find out what it means.
2. If it accepts a fixed list of values, add it to `ENUMS` in
   `scripts/sh_core.py`. The CLI and the MCP server both read that, so one
   line covers both.
3. If a search should look at it, add it to `SEARCH_FIELDS` and give it a
   weight in `FIELD_WEIGHTS`.

Nothing else needs changing. Both ways in read the header, so `db.py add` and
`update_record` accept the column as soon as it is in the file, SQL sees it on
the next `connect()`, and `db_overview` reports it to agents by itself.

## lexicon.csv

The one file here with rows in it: the 166 seed spellings, so a fresh checkout
starts with a working corrector instead of an empty one. Grow the live list
with the `add_term` tool rather than by hand, so the format and the `kind`
scoping stay right — [MCP.md](../MCP.md) explains why that scoping matters.
