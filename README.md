# SmartHomes — information database

Everything we learn about suppliers, products, prices, calls and customers
lives in this folder. It grows one record at a time.

Picking this up after a break? [HANDOFF.md](HANDOFF.md) is the current state
and what is still open, [docs/architecture.md](docs/architecture.md) explains
every component and why it is there, and [CLAUDE.md](CLAUDE.md) is the rules
that must not be broken.

The six CSV files in `data/` **are** the database. They open in Excel, they
are plain text, and nothing else holds a second copy of the truth. `data/` is
also its own private git repository, separate from the public one holding
these tools - the last section of [docs/architecture.md](docs/architecture.md)
explains why, and what that means when you commit.

## The folders

| Folder | What goes in it |
|---|---|
| `data/` | The six tables. The real data. Back this up. |
| `schema/` | Header-only templates. The column definitions live here - [schema/README.md](schema/README.md). |
| `notes/` | One markdown file per call or meeting — the full story, in your own words. |
| `raw/` | Untouched source material: screenshots, price list PDFs, store pages, exports. |
| `scripts/` | The engine, the command line, the MCP server and the tests. |
| `exports/` | Generated sheets and reports. Safe to delete; rebuilt on demand. |
| `agy/` | Where the Antigravity CLI runs, with its instructions and skill. |
| `bridge/` | The Discord bot, so other people can add things without this machine. |
| `docs/` | Why things are the way they are: every component, and the multi-database design. |

An agent reaches the database through the MCP server, which hands it 21 typed
tools instead of the raw files — see [MCP.md](MCP.md).

`data/` also holds four supporting files the tools maintain: `lexicon.csv`
(correct spellings), `corrections.csv` (what was typed before it was fixed),
`audit.csv` (who did what) and `_archive.csv` (removed rows, recoverable).
[SCHEMA.md](SCHEMA.md) describes them.

## The six tables

| Table | One row is… | Id looks like |
|---|---|---|
| `suppliers.csv` | A company we can buy from — wholesaler, factory, **or an online store** | `SUP-001` |
| `contacts.csv` | A person at one of those suppliers | `CNT-001` |
| `products.csv` | A thing we buy or sell, described once | `PRD-001` |
| `prices.csv` | **One price, from one supplier, on one date** — the core table | `PRC-0001` |
| `calls.csv` | One phone call or WhatsApp conversation | `CALL-0001` |
| `leads.csv` | A customer who enquired | `LEAD-001` |

An online store is just a supplier with `type=online_store` and its address in
the `website` column. That way a price off a website and a price off a phone
call land in the same table and can be compared directly.

`prices.csv` never overwrites. A new price for the same product and supplier is
a **new row with a new date**, so the price history stays intact.

Field-by-field definitions and the allowed values are in [SCHEMA.md](SCHEMA.md).

## Adding information — four ways

**1. Just tell an agent.** Paste the call notes or the store page and say "add
this". It finds the supplier even if the spelling is different, writes the
rows, keeps the ids consistent, and files the long notes in `notes/`. This is
the way to expect most of the time, and it is what the MCP server is for.

**2. The command line** — it fills in the id, today's date and the defaults,
refuses bad values, and accepts a supplier or product **by name**:

```
cd D:\SmartHomes
python scripts/db.py add supplier name="Noor Electric" type=wholesaler city=Cairo phone=01000000000
python scripts/db.py add product name="Smart switch 2 gang" category=switches brand=Tuya protocol=zigbee
python scripts/db.py add price supplier="noor electric" product="2 gang switch" price=850 source=phone_call qty_min=10
```

**3. Discord.** For everyone else. `bridge/` runs a bot on this machine that
other people can talk to in plain Arabic or English — *"Noor quoted 850 for
the 2 gang switch, 790 over 50 pieces"* — and it records the rows, asks when
something is ambiguous, and signs each entry with who sent it. It can reach
the database tools and nothing else. See [bridge/README.md](bridge/README.md).

**4. Excel.** Open the CSV, add a row at the bottom, save as CSV. Then run
`python scripts/db.py check` to catch typos.

## Asking questions

```
python scripts/db.py check              # typos, bad dates, broken links
python scripts/db.py stats              # how much we have, latest prices
python scripts/db.py find "nour"        # fuzzy search every table
python scripts/db.py best               # cheapest known price per product
python scripts/db.py best "2 gang switch"   # every live offer for one item
python scripts/db.py supplier "nour"    # one supplier's full history + sheet
python scripts/db.py item "2 gang switch"   # one product's full history + sheet
python scripts/db.py followups          # calls and leads waiting on us
python scripts/db.py test               # run all six test suites
python scripts/test_models.py           # does a model behave well enough (clears the database)
python scripts/db.py build              # write exports/smarthomes.db
python scripts/db.py export-web --ids PRD-001 --out products.json   # public facts for the website
python scripts/db.py query "select supplier, price from offers order by price"
```

`offers` is a ready-made view that joins prices to products and suppliers, so
most questions are one short query against it. Or skip SQL and ask in plain
words.

Searching is tolerant of spelling: `find "nour"` turns up `El Nour Electric`,
`شركة النور` and `Noor Elecric` alike, and `find "lamb"` finds the lamp.
[MCP.md](MCP.md) explains how, and where it deliberately asks instead of
guessing.

## Three rules worth keeping

1. **Search before you add.** Names arrive spelled many ways and in two
   alphabets. Adding without searching creates the same company twice, which
   is the main way a database like this gets ruined. Both the agent tools and
   the command line check for you, but only if you let them.
2. **Write it down the same day.** A price remembered a week later is a rumour —
   that is what the `confidence` column is for.
3. **Always record where it came from.** `source` and `source_ref` are what let
   us trust a number six months from now.

Misspellings are handled for you. A wrong spelling is corrected to one correct
form on the way in and you are told it happened; a word that is merely close
to a known one produces a question instead. Genuinely different names for the
same thing — the Arabic spelling of a company, a shop's own product title —
belong in `aka`, not the lexicon. The difference matters and
[MCP.md](MCP.md) spells it out.
