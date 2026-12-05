# Schema

Conventions that hold everywhere:

- **Dates** are `YYYY-MM-DD` (2026-12-04). `datetime` is `YYYY-MM-DD HH:MM`.
- **Money** is a plain number, no currency symbol, no thousands separator.
  The currency goes in its own column. Default `EGP`.
- **Phones** keep their leading zero (`01000000000`). If Excel eats it, format
  the column as Text.
- **Empty is allowed** everywhere except the id. Record what you know, leave
  the rest blank; don't guess.
- Columns with a fixed list of values are marked **(enum)** below. Both the
  command line and the MCP server reject anything off the list, so the
  lists stay honest. Need a new value? Add it to `ENUMS` in
  `scripts/sh_core.py` - one place, both paths.
- **The columns themselves live only in the CSV header row**, which is read at
  runtime. Adding or renaming one means editing `schema/<table>.csv` and
  `data/<table>.csv` together, and then describing it here. The how and the
  traps are in [schema/README.md](schema/README.md).
- **Names may be written in Arabic or Latin letters**, whichever the source
  used. Searching handles either and does not care about spelling; see
  [MCP.md](MCP.md). Write the name the way the supplier writes it and put
  alternates in `aka`.

---

## suppliers.csv — who we can buy from

`SUP-001`. An online store belongs here too, with `type=online_store`.

| Column | Meaning |
|---|---|
| `supplier_id` | `SUP-001`, assigned once, never reused |
| `name` | Company or store name as they say it. Either alphabet. |
| `aka` | Other spellings we have confirmed by hand, separated by `;` - e.g. `Noor Electric; النور`. Searched as strongly as the name, so a spelling recorded here is never asked about again. |
| `type` | **(enum)** manufacturer, distributor, wholesaler, retailer, online_store, installer, freelancer, other |
| `category` | What they are good for — "switches, sensors", "cameras", free text |
| `city` / `area` | Cairo / Bab El Louk |
| `phone` / `whatsapp` | Main line. Person-specific numbers go in `contacts.csv` |
| `email` / `website` | For an online store, `website` is the shop address |
| `address` | Street address or a maps link |
| `payment_terms` | "cash on delivery", "50% upfront", "30 days" |
| `rating` | 1–5, your own judgement of dealing with them |
| `status` | **(enum)** prospect, active, inactive, blacklisted |
| `first_contact` / `last_contact` | Dates |
| `notes` | Anything that doesn't fit above |

## contacts.csv — the people

`CNT-001`. One row per human. A supplier with three salesmen gets three rows.

| Column | Meaning |
|---|---|
| `contact_id` | `CNT-001` |
| `supplier_id` | Which supplier they work for (must exist in `suppliers.csv`) |
| `name` / `role` | "Mr Noor" / "sales manager" |
| `phone` / `whatsapp` / `email` | Their own, direct |
| `preferred_channel` | call, whatsapp, email |
| `best_time` | "after 2pm", "not Fridays" — saves wasted calls |
| `notes` | Who they report to, what they're good for, how they negotiate |

## products.csv — what we buy and sell

`PRD-001`. Describe a product **once** here, then prices refer to it. One row
per distinct thing you'd order: a 2-gang switch and a 3-gang switch are two rows.

| Column | Meaning |
|---|---|
| `product_id` | `PRD-001` |
| `name` | How we refer to it: "Smart switch 2 gang" |
| `aka` | Other names for the same item, separated by `;` - the supplier's own description, a shop listing title |
| `category` | **(free text, keep it consistent)** lighting, switches, sensors, security, climate, access, energy, network, audio, curtains, other |
| `subcategory` | "motion sensor", "door lock" |
| `brand` / `model` | Tuya / TS0012 |
| `protocol` | **(enum)** zigbee, zwave, wifi, bluetooth, matter, thread, knx, rs485, wired, ip, other |
| `power` | "AC 220V", "battery CR2032", "PoE" |
| `specs` | Key numbers in one line |
| `unit` | What one of it is: piece, metre, set, licence |
| `notes` | Compatibility traps, what it does and doesn't work with |

## prices.csv — the core table

`PRC-0001`. **One row = one price, from one supplier, on one date.**
Never edit an old row to update a price; add a new one. The history is the
point — it shows who is drifting up and who holds their price.

| Column | Meaning |
|---|---|
| `price_id` | `PRC-0001` |
| `date` | The day we heard this price. Defaults to today |
| `product_id` | Must exist in `products.csv` |
| `supplier_id` | Must exist in `suppliers.csv` |
| `source` | **(enum)** phone_call, whatsapp, online_store, showroom_visit, catalog, email, exhibition, referral, website, marketplace, word_of_mouth, other |
| `source_ref` | The proof: product URL, `CALL-0004`, `raw/noor-pricelist.pdf` |
| `price` | Number only |
| `currency` | `EGP` unless stated |
| `unit` | What the price buys — should match the product's unit |
| `qty_min` | Minimum order this price needs. Blank = any quantity |
| `in_stock` | **(enum)** yes, no, partial, unknown |
| `lead_time_days` | How long until delivery |
| `warranty_months` | What they promise |
| `includes_install` | **(enum)** yes, no, unknown |
| `valid_until` | If they gave the quote an expiry |
| `confidence` | **(enum)** confirmed (written/invoiced), quoted (they said it), estimate (ballpark), rumor (heard secondhand) |
| `collected_by` | Who got it |
| `notes` | The texture: "drops to 790 above 50 pcs", "cash only" |

Tiered pricing: one row per tier, same product and supplier, different
`qty_min`. Tiers are kept apart everywhere they are reported - 790 for
fifty pieces is not a price drop from 850 for ten, and nothing in here
will tell you it is. A blank `qty_min` means any quantity.

## calls.csv — the conversation log

`CALL-0001`. The index of who we spoke to and what came of it. The long version
goes in `notes/`.

| Column | Meaning |
|---|---|
| `call_id` | `CALL-0001` |
| `datetime` | `2026-12-04 14:30`. Defaults to now |
| `direction` | **(enum)** in, out |
| `counterparty_type` | **(enum)** supplier, customer, installer, other |
| `supplier_id` | Fill if it was a supplier |
| `lead_id` | Fill if it was a customer |
| `contact_name` / `phone` | Who actually answered |
| `duration_min` | Number |
| `topic` | Three words: "switch pricing" |
| `outcome` | **(enum)** quote_received, info_only, no_answer, callback_requested, negotiating, deal, lost, follow_up, other |
| `next_action` / `next_action_date` | What we owe them and by when — `db.py followups` reads these |
| `note_file` | `notes/2026-12-04-noor-electric.md` if there's a long version |
| `summary` | One or two sentences, so the row is useful on its own |

Any price mentioned on the call also gets its own row in `prices.csv`, with
`source=phone_call` and `source_ref=CALL-0001`.

## leads.csv — customers who enquired

`LEAD-001`. One row per potential customer, updated in place as they move
through the stages.

| Column | Meaning |
|---|---|
| `lead_id` | `LEAD-001` |
| `date` | First contact |
| `name` / `phone` / `whatsapp` | |
| `city` / `area` | |
| `source` | **(enum)** phone_call, whatsapp, facebook, instagram, referral, walk_in, website, marketplace, exhibition, other — where they found us |
| `project_type` | apartment, villa, office, retrofit, new build |
| `unit_size` | "180 m2" |
| `rooms` | Number of rooms in scope |
| `budget` | Number, what they said they'd spend |
| `currency` | `EGP` |
| `needs` | What they asked for, in their words |
| `stage` | **(enum)** new, contacted, site_visit, quoted, negotiating, won, lost, on_hold |
| `owner` | Who on our side is handling it |
| `next_action` / `next_action_date` | |
| `notes` | |

Unlike prices, a lead's `stage` **is** edited in place — it's a current state,
not a historical fact.

---

## The supporting files

These four are not tables you enter data into. They're written by the tools.

### lexicon.csv — correct spellings

The list of words the database knows how to spell, and the wrong spellings it
fixes on the way in. See [MCP.md](MCP.md) for how correction works and why it
can't run wild.

| Column | Meaning |
|---|---|
| `term_id` | `LEX-001` |
| `canonical` | The correct spelling. This is what gets stored. |
| `variants` | Wrong spellings that become it, separated by `;`. **Blank is meaningful**: it protects the word from ever being "corrected" into something else. That's why `hub`, `hue`, `bridge` and `meter` are in here with no variants. |
| `kind` | **(enum)** product_word, brand, category, city, unit, supplier_word — decides which columns it applies to. A `unit` term only ever touches the `unit` column. |
| `notes` | Why, when it isn't obvious |

Add to it with the `add_term` tool rather than by hand, so the format stays
right. Arabic entries map a misspelled Arabic word to the correct Arabic one;
nothing here translates between languages.

### corrections.csv — what was actually typed

Append-only. Every correction, so nothing anyone wrote is ever lost even
though the record holds the fixed form. Also the raw material for extending
the lexicon: real misspellings, already sorted by how often they happen.

`ts, actor, table, record_id, field, typed, stored, term_id`

### audit.csv — who did what

Append-only. Every add, update, removal, restore and refused tool call.

`ts, actor, source, action, table, record_id, detail`

`source` is `local` for the command line, `discord` for the bridge. For
anything written through Discord the bridge adds its own line naming the
sender — that one doesn't rely on the agent passing `by`, so it's the one to
trust.

### _archive.csv — removed rows

Nothing is ever really deleted. `remove_record` copies the row here first and
`restore_record` reads it back.

`removed_at, table, record_id, reason, row, row_json`

The row is stored twice on purpose: `row` is readable in Excel, `row_json` is
what restore uses, because a note containing ` | ` would break the readable
form.
