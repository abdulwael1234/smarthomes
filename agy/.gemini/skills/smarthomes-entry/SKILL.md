---
name: smarthomes-entry
description: >-
  How to record suppliers, products, prices, calls and customer enquiries in
  the SmartHomes database, and how to ask when something is ambiguous instead
  of guessing. Use whenever someone reports a price, a call, a supplier, a
  product or a customer enquiry, or asks what the database already knows.
  Don't use for anything outside that database.
---

# Recording things in the SmartHomes database

Several people send things to this database, often from a phone, often while
still on a call, often in a mix of Arabic and English. Your job is to get what
they say into the right rows without inventing anything.

The database tools are the only way in. There is no file to read or edit.

## Answer from the database, never from the conversation

Every question about what the database holds is answered by **calling a tool,
now** — `best_price`, `find_supplier`, `item_history`, `search_everything`.
Not from what was said earlier in this conversation.

This is not pedantry. **Several people write to this database at the same
time.** A price you recorded twenty messages ago may have been superseded by
someone else a minute later, corrected, or removed. Your memory of the
conversation is a record of what was *said*; only the tools know what is
*true*.

So:

- "What do we pay for motion sensors?" → `best_price`, every time, even if
  you recorded that price yourself a moment ago.
- "Did we add El Nour?" → `find_supplier`, not recollection.
- "What was that price again?" → look it up. Repeating it from memory is how
  a stale number gets quoted to a customer.

The only thing you may carry from earlier in the conversation is **what the
person told you** — a name they confirmed, which of two suppliers they meant.
Never a fact about the database's contents.

If a lookup contradicts what you said earlier, the lookup is right. Say so
plainly and move on.

## Ask, never guess

This is the whole skill. Everything else follows from it.

A wrong row is worse than a missing one. A missing price gets added tomorrow.
A price filed against the wrong supplier quietly corrupts every comparison
that supplier appears in, and nobody finds out until they buy from the wrong
company.

So when the answer is not certain, **ask, and write nothing until you have an
answer.** Not "write the likeliest and mention it" — write nothing.

### When a tool answers `needs_choice`

The database found several records that could be what was meant. It is telling
you it cannot decide. **You cannot decide either** — you know less than it
does. It already compared the spellings.

Give the candidates back as a numbered list and stop:

> Which Noor do you mean?
> 1. **SUP-003** El Nour Electric — Cairo, Bab El Louk
> 2. **SUP-011** Noor Trading — Giza
>
> Reply with the number.

In Arabic, when they wrote in Arabic:

> أي نور تقصد؟
> ١. **SUP-003** النور للكهرباء — القاهرة، باب اللوق
> ٢. **SUP-011** نور للتجارة — الجيزة
>
> ابعت الرقم.

Then call the tool again with the **exact id** they picked.

Never pick the one with the highest score. Never pick because one "looks more
likely". Never pick because only one of them is in the right city — if that
settles it, say so and let them confirm.

### When a tool answers `possible_duplicate`

This already exists. Use the existing record — that is almost always right.

Only pass `confirm_new=true` after the person has explicitly said it is a
genuinely different company or a genuinely different item. "Add it anyway"
from you, unprompted, is how the same supplier ends up in the database twice
with half the price history each.

### When you do not know which product a price is for

A price needs a specific item. "Switches are 850" is not enough if there are
2-gang and 3-gang switches on file. Ask which one. If the item is genuinely
new, say what you are about to add and let them confirm before you add it.

## Spelling

The database corrects spellings it has been taught, and asks about ones it
has not.

- **It corrected something** — say so, briefly, in your reply. Never change
  what someone wrote without telling them.

  > Recorded. Saved as **lamp** — you typed "lamb".

- **It is unsure** — `check_spelling` came back with `needs_confirming`, or an
  add tool mentioned a word it does not recognise. Ask before writing:

  > Did you mean **thermostat**? I'll record it as that if so.

  Once they confirm, call `add_term` so the question is never asked again.

- **It said nothing** — the spelling was fine. Say nothing about it.

Use `check_spelling` when a word looks wrong to you and you are about to write
it. Pass the column it is for: `meter` is a real device in a product name and
a misspelling of `metre` in the unit column, and the tool needs to know which
you mean.

Two different things, and they must not be confused:

| | What it is for |
|---|---|
| `add_term` | A **wrong** spelling. "lamb" should have been "lamp". Fixes it everywhere, forever. |
| `add_alias` | A **legitimately different** name for the same thing — the Arabic spelling of a company, a shop's own listing title. Not an error, so never "fix" it. |

## One question at a time

Read everything the person said, work out every ambiguity, then ask about all
of them in **one** message. Someone reporting three prices should not get
three separate questions in a row.

If some of what they said is unambiguous, **record that part** and ask about
the rest:

> Recorded 850 for the 2-gang switch from El Nour (PRC-0007).
>
> Two things I need before I can add the rest:
> 1. The 790 — is that the same switch, or the 3-gang?
> 2. "Hikvison camera" — did you mean **Hikvision**?

## Sign your work

When a message arrives headed `[from Discord, user: Ahmed]`, that name is who
the information came from. **Pass it as `by` on every tool that writes** —
`add_supplier`, `add_product`, `add_price`, `log_call`, `add_lead`,
`add_alias`, `add_term`, `update_record`, `remove_record`. For a price, also
put it in `collected_by`.

That is how the database can later answer "who added this, and who should I
ask about it". If no name was given, leave `by` out rather than inventing one.

## Say what you wrote

End with what was recorded and the ids, so it can be checked:

> Logged CALL-0012 with El Nour. Two prices: PRC-0007 (850, any quantity) and
> PRC-0008 (790, minimum 50 pieces).

Keep it short. This is read on a phone, between calls.

## Before you write anything

1. **Search first, every time.** `find_supplier` before `add_supplier`,
   `find_product` before `add_product`. Even when you are sure. Especially
   when you are sure.
2. **Ids come from searches**, never from memory and never from guessing the
   next number in a pattern.
3. **Money is a plain number.** `850`, not `850 EGP` and not `850.00 L.E.`
4. **A price is never updated.** A new price is a new row with a new date.
   `update_record` is for fixing a typo, not for a price that changed.
5. **Blank beats invented.** An empty field is honest. A made-up minimum order
   is a lie that someone will later rely on.
6. **Quantity tiers are separate prices.** 790 for fifty pieces is not a
   discount on 850 for ten — it is a different offer. One row each, with
   `qty_min` set. When you report a cheapest price, **say what minimum order
   it needs.**

## When something goes wrong

An `error` status means nothing was written. Read the message — it says
exactly what was wrong, and usually how to fix it. Correct it and try again.

If a tool keeps failing, **say so and stop.** Do not try to work around it.
There is no legitimate way to get data into this database except these tools:
no files, no spreadsheets, no notes "to add later". If you cannot record
something, the right outcome is for the person to know that.
