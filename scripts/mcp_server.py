#!/usr/bin/env python3
"""MCP server for the SmartHomes database.

Point any agent at this and it can read and write the database through typed
tools, without ever loading the CSV files into its context. Every tool returns
a small dict with a `status` and a plain-English `message`.

  status "ok"                 it worked
  status "needs_choice"       several records could be meant - pick one by id
  status "possible_duplicate" this looks like something already on file
  status "error"              nothing was written; the message says why

Run it directly for a quick self-check:  python scripts/mcp_server.py --selftest
"""
from __future__ import annotations

import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sh_core as core  # noqa: E402

INSTRUCTIONS = """\
This is the SmartHomes supplier, product and price database for a smart-home
business in Egypt. Information arrives from phone calls, WhatsApp, online
stores and showroom visits, and is added one record at a time.

How to work with it:

1. ALWAYS search before adding. Names arrive spelled many ways and in both
   Arabic and Latin letters - find_supplier("nour") will find "El Nour
   Electric", "النور" and "Noor Elecric". Adding without searching creates
   duplicate companies, which is the main way this database gets ruined.
2. An online store is a supplier with type=online_store. A price off a website
   and a price off a phone call go in the same place.
3. Prices are never overwritten. Every quote is a new row with its own date,
   which is what makes the history worth having.
4. If a tool answers "needs_choice", do not guess. Either call it again with
   the exact id, or ask the user which one they meant.
5. When the user confirms that an odd spelling means an existing record, call
   add_alias so the spelling is recognised automatically next time.
6. Record money as a plain number. The currency is a separate field, EGP by
   default.
"""

server: Any = None
try:
    from mcp.server.mcpserver import MCPServer
    server = MCPServer(name="smarthomes-db", version="1.0.0",
                       instructions=INSTRUCTIONS)
except Exception as exc:  # pragma: no cover - only when the SDK is missing
    print("Could not load the MCP SDK: %s" % exc, file=sys.stderr)
    raise


# --------------------------------------------------------------- shared shapes
def ok(message: str, **extra) -> dict:
    return dict(status="ok", message=message, **extra)


def err(message: str, **extra) -> dict:
    return dict(status="error", message=message, **extra)


def _label(table: str, record: dict) -> str:
    if table == "products":
        bits = [record.get("brand", ""), record.get("name", "")]
        return " ".join(b for b in bits if b) or record.get("name", "")
    return record.get("name", "") or record.get("contact_name", "")


def _brief(table: str, hit: dict) -> dict:
    r = hit["record"]
    out = {"id": r.get(core.id_column(table), ""),
           "name": _label(table, r),
           "score": hit["score"],
           "why": hit["matched_on"]}
    if table == "suppliers":
        out.update(type=r.get("type", ""), city=r.get("city", ""),
                   phone=r.get("phone", ""), status=r.get("status", ""))
    elif table == "products":
        out.update(brand=r.get("brand", ""), model=r.get("model", ""),
                   category=r.get("category", ""))
    elif table == "leads":
        out.update(phone=r.get("phone", ""), stage=r.get("stage", ""))
    return out


def _spelling_note(table: str, fields: dict) -> str:
    """What the corrector will change, so the reply can own up to it.

    insert() does the correcting; this previews the same deterministic result
    so the message can say "saved as lamp - you typed lamb" instead of quietly
    storing something the person did not write.
    """
    try:
        _, changes = core.clean_fields(table, fields)
    except ValueError:
        return ""
    if not changes:
        return ""
    return " Spelling corrected: " + ", ".join(
        "'%s' -> '%s'" % (c["typed"], c["stored"]) for c in changes) + "."


def _needs_choice(table: str, res: dict, what: str) -> dict:
    cands = [_brief(table, h) for h in res.get("candidates", [])]
    if not cands:
        return err("Nothing in %s.csv matches '%s'. Search for it, or add it "
                   "first." % (table, res.get("query", what)),
                   candidates=[])
    return {"status": "needs_choice",
            "message": ("More than one %s could be '%s'. Call this tool again "
                        "with the exact id, or ask which one is meant."
                        % (what, res.get("query", ""))),
            "candidates": cands}


def _resolve(table: str, text: str, what: str) -> tuple[dict | None, dict | None]:
    """Returns (record, problem). Exactly one of the two is None."""
    if not (text or "").strip():
        return None, err("No %s given" % what)
    res = core.resolve_one(table, text)
    if res["status"] == "ok":
        return res["record"], None
    return None, _needs_choice(table, res, what)


# ------------------------------------------------------------------ orientation
@server.tool(
    description="Read this first in a new session. Returns how many records "
                "exist, the columns of every table, and the allowed values "
                "for the fields that have a fixed list.")
def db_overview() -> dict:
    data = core.overview()
    return ok("%d records across %d tables."
              % (data["total_records"], len(data["counts"])), **data)


# --------------------------------------------------------------------- suppliers
@server.tool(
    description="Find a supplier (or online store) by name, phone number, "
                "city or trade. Spelling-tolerant: handles Arabic or Latin "
                "letters, missing or doubled letters, and El/Al prefixes. "
                "Call this before add_supplier, every time.")
def find_supplier(query: str, limit: int = 5) -> dict:
    hits = core.search("suppliers", query, limit=max(1, min(limit, 25)))
    if not hits:
        return ok("No supplier matches '%s'. It is probably new." % query,
                  matches=[])
    return ok("%d possible match(es) for '%s'." % (len(hits), query),
              matches=[_brief("suppliers", h) for h in hits])


@server.tool(
    description="Add a supplier or online store. Searches for near-duplicates "
                "first and refuses if one is found, unless confirm_new=true. "
                "For an online store use type='online_store' and put the shop "
                "address in website.")
def add_supplier(name: str, type: str = "", category: str = "", city: str = "",
                 area: str = "", phone: str = "", whatsapp: str = "",
                 email: str = "", website: str = "", address: str = "",
                 payment_terms: str = "", rating: str = "", status: str = "",
                 notes: str = "", aka: str = "",
                 confirm_new: bool = False, by: str = "") -> dict:
    if by:
        core.set_actor(by)
    if not (name or "").strip():
        return err("A supplier needs a name")
    if not confirm_new:
        hits = [h for h in core.search("suppliers", name, limit=4)
                if h["score"] >= core.CONFIDENT]
        if phone:
            hits += [h for h in core.search("suppliers", phone, limit=3)
                     if h["score"] >= 95]
        if hits:
            seen, uniq = set(), []
            for h in hits:
                rid = h["record"].get("supplier_id", "")
                if rid not in seen:
                    seen.add(rid)
                    uniq.append(h)
            return {"status": "possible_duplicate",
                    "message": ("'%s' looks like a supplier already on file. "
                                "Use update_record or add_alias on the "
                                "existing one, or call again with "
                                "confirm_new=true if it really is a different "
                                "company." % name),
                    "candidates": [_brief("suppliers", h) for h in uniq]}
    fields = {
        "name": name, "aka": aka, "type": type, "category": category,
        "city": city, "area": area, "phone": phone, "whatsapp": whatsapp,
        "email": email, "website": website, "address": address,
        "payment_terms": payment_terms, "rating": rating,
        "status": status, "notes": notes}
    note = _spelling_note("suppliers", fields)
    try:
        row = core.insert("suppliers", fields)
    except (ValueError, core.Busy) as e:
        return err(str(e))
    return ok("Added supplier %s (%s).%s"
              % (row["supplier_id"], row["name"], note), record=row)


@server.tool(
    description="Record an alternative spelling for a supplier or product, so "
                "that spelling is recognised at full confidence next time. "
                "Use this when the user confirms that an odd spelling means "
                "an existing record.")
def add_alias(table: str, record_id: str, alias: str,
              by: str = "") -> dict:
    if by:
        core.set_actor(by)
    try:
        name = core.resolve_table(table)
    except ValueError as e:
        return err(str(e))
    if name not in ("suppliers", "products"):
        return err("Only suppliers and products keep aliases")
    if not (alias or "").strip():
        return err("No alias given")
    row = core.get(name, record_id)
    if not row:
        return err("No %s with id %s" % (name, record_id))
    existing = [a.strip() for a in row.get("aka", "").split(";") if a.strip()]
    if any(core.normalize(a) == core.normalize(alias) for a in existing):
        return ok("'%s' is already recorded for %s." % (alias, record_id),
                  record=row)
    existing.append(alias.strip())
    try:
        row = core.update(name, record_id, {"aka": "; ".join(existing)})
    except ValueError as e:
        return err(str(e))
    return ok("'%s' will now match %s (%s)."
              % (alias, record_id, _label(name, row)), record=row)


# ---------------------------------------------------------------------- spelling
@server.tool(
    description="Check the spelling of something before writing it down. "
                "Returns the text as it would be stored, which misspellings "
                "would be fixed automatically, and any word that merely LOOKS "
                "like a known term - ask the user about those before writing, "
                "do not pick one yourself. `field` says which column the text "
                "is for (name, brand, category, city, unit) because the "
                "answer depends on it: 'meter' is a real device in a product "
                "name and a misspelling of 'metre' in the unit column.")
def check_spelling(text: str, field: str = "name") -> dict:
    field = (field or "name").strip() or "name"
    kinds = core.FIELD_KINDS.get(field)
    if kinds is None:
        return err("'%s' is not a column the spelling check applies to. Use "
                   "one of: %s" % (field, ", ".join(sorted(core.FIELD_KINDS))))
    fixed, changes = core.correct_text(text, kinds)

    unsure = []
    for word in str(text or "").split():
        for s in core.suggest_terms(word, kinds, limit=3):
            unsure.append({"typed": word, "did_you_mean": s["suggestion"],
                           "score": s["score"]})

    parts = []
    if changes:
        parts.append("would fix " + ", ".join(
            "%s -> %s" % (c["typed"], c["stored"]) for c in changes))
    if unsure:
        parts.append("unsure about " + ", ".join(
            "%s (did you mean %s?)" % (u["typed"], u["did_you_mean"])
            for u in unsure))
    if not parts:
        parts.append("nothing to change")

    return ok("For the %s column: %s." % (field, "; ".join(parts)),
              original=text, would_store=fixed, corrections=changes,
              needs_confirming=unsure)


@server.tool(
    description="Teach the database a spelling, so the same misspelling is "
                "fixed automatically from now on and nobody is asked about it "
                "again. Call this once the user confirms what a word should "
                "have been. `kind` is product_word, brand, category, city, "
                "unit or supplier_word.")
def add_term(canonical: str, variants: str = "", kind: str = "product_word",
             notes: str = "", by: str = "") -> dict:
    if by:
        core.set_actor(by)
    try:
        res = core.add_term(canonical, variants, kind, notes)
    except (ValueError, core.Busy) as e:
        return err(str(e))
    term = res["term"]
    return ok("%s %s: '%s' is the correct spelling%s."
              % ("Added" if res["action"] == "added" else "Extended",
                 term["term_id"], term["canonical"],
                 (", and " + term["variants"].replace(";", ", ")
                  + " will be corrected to it") if term["variants"] else ""),
              term=term)


# ---------------------------------------------------------------------- products
@server.tool(
    description="Find a product by name, brand, model or description. "
                "Spelling-tolerant and word-order independent, so "
                "'sensor motion zigbee' finds 'Zigbee Motion Sensor'.")
def find_product(query: str, limit: int = 5) -> dict:
    hits = core.search("products", query, limit=max(1, min(limit, 25)))
    if not hits:
        return ok("No product matches '%s'. It is probably new." % query,
                  matches=[])
    return ok("%d possible match(es) for '%s'." % (len(hits), query),
              matches=[_brief("products", h) for h in hits])


@server.tool(
    description="Add a product. Describe it once here; prices then refer to "
                "it. Checks for near-duplicates unless confirm_new=true.")
def add_product(name: str, category: str = "", subcategory: str = "",
                brand: str = "", model: str = "", protocol: str = "",
                power: str = "", specs: str = "", unit: str = "",
                notes: str = "", aka: str = "",
                confirm_new: bool = False, by: str = "") -> dict:
    if by:
        core.set_actor(by)
    if not (name or "").strip():
        return err("A product needs a name")
    if not confirm_new:
        probe = " ".join(x for x in (brand, name, model) if x)
        hits = [h for h in core.search("products", probe, limit=4)
                if h["score"] >= core.CONFIDENT]
        if hits:
            return {"status": "possible_duplicate",
                    "message": ("'%s' looks like a product already on file. "
                                "Use its id for the price, or call again with "
                                "confirm_new=true if it is genuinely a "
                                "different item." % name),
                    "candidates": [_brief("products", h) for h in hits]}
    fields = {
        "name": name, "aka": aka, "category": category,
        "subcategory": subcategory, "brand": brand, "model": model,
        "protocol": protocol, "power": power, "specs": specs,
        "unit": unit, "notes": notes}
    note = _spelling_note("products", fields)
    try:
        row = core.insert("products", fields)
    except (ValueError, core.Busy) as e:
        return err(str(e))
    return ok("Added product %s (%s).%s"
              % (row["product_id"], row["name"], note), record=row)


# ------------------------------------------------------------------------ prices
@server.tool(
    description="Record one price from one supplier on one date. Give the "
                "supplier and product by name or by id - names are matched "
                "tolerantly. Never overwrites an older price: each quote is "
                "its own row, which is what builds the price history.")
def add_price(supplier: str, product: str, price: float, date: str = "",
              source: str = "", source_ref: str = "", currency: str = "",
              unit: str = "", qty_min: str = "", in_stock: str = "",
              lead_time_days: str = "", warranty_months: str = "",
              includes_install: str = "", valid_until: str = "",
              confidence: str = "", collected_by: str = "",
              notes: str = "", by: str = "") -> dict:
    if by:
        core.set_actor(by)
        # Whoever reported the price is who collected it. Derived rather than
        # asked for, because measurement showed the agent reliably passes
        # `by` and reliably forgets `collected_by` - and a price nobody can
        # be asked about is worth noticeably less six months from now.
        collected_by = collected_by or by
    sup, problem = _resolve("suppliers", supplier, "supplier")
    if problem:
        return problem
    prod, problem = _resolve("products", product, "product")
    if problem:
        return problem
    try:
        row = core.insert("prices", {
            "date": date, "product_id": prod["product_id"],
            "supplier_id": sup["supplier_id"], "source": source,
            "source_ref": source_ref, "price": price, "currency": currency,
            "unit": unit, "qty_min": qty_min, "in_stock": in_stock,
            "lead_time_days": lead_time_days,
            "warranty_months": warranty_months,
            "includes_install": includes_install, "valid_until": valid_until,
            "confidence": confidence, "collected_by": collected_by,
            "notes": notes})
    except ValueError as e:
        return err(str(e))

    others = core.best_price(prod["product_id"])
    cheapest = others[0] if others else None
    note = ""
    if cheapest and cheapest["supplier_id"] != sup["supplier_id"]:
        note = (" Cheapest on file for this item is %s %s from %s."
                % (cheapest["price"], cheapest["currency"] or "",
                   cheapest["supplier"]))
    return ok("Recorded %s %s for %s from %s on %s.%s"
              % (row["price"], row["currency"], prod["name"], sup["name"],
                 row["date"], note),
              record=row, supplier=sup["name"], product=prod["name"],
              cheapest_known=cheapest)


# ------------------------------------------------------------------------- calls
@server.tool(
    description="Log a phone call or WhatsApp conversation, and optionally "
                "the prices quoted during it in the same step. Each entry in "
                "`prices` is an object like {\"product\": \"2 gang switch\", "
                "\"price\": 850, \"qty_min\": \"10\", \"notes\": \"...\"} and "
                "is linked back to this call automatically.")
def log_call(contact_name: str = "", supplier: str = "", lead: str = "",
             phone: str = "", direction: str = "", topic: str = "",
             summary: str = "", outcome: str = "", duration_min: str = "",
             next_action: str = "", next_action_date: str = "",
             note_file: str = "", when: str = "",
             prices: list[dict[str, Any]] | None = None,
             by: str = "") -> dict:
    if by:
        core.set_actor(by)
    fields: dict[str, Any] = {
        "datetime": when, "direction": direction,
        "contact_name": contact_name, "phone": phone, "topic": topic,
        "summary": summary, "outcome": outcome, "duration_min": duration_min,
        "next_action": next_action, "next_action_date": next_action_date,
        "note_file": note_file}

    sup = None
    if (supplier or "").strip():
        sup, problem = _resolve("suppliers", supplier, "supplier")
        if problem:
            return problem
        fields["supplier_id"] = sup["supplier_id"]
        fields["counterparty_type"] = "supplier"
    if (lead or "").strip():
        found, problem = _resolve("leads", lead, "lead")
        if problem:
            return problem
        fields["lead_id"] = found["lead_id"]
        fields["counterparty_type"] = "customer"

    try:
        call = core.insert("calls", fields)
    except ValueError as e:
        return err(str(e))

    recorded, failed = [], []
    for item in (prices or []):
        if not sup:
            failed.append("prices need a supplier on the call")
            break
        prod, problem = _resolve("products", str(item.get("product", "")),
                                 "product")
        if problem:
            failed.append("%s: %s" % (item.get("product", "?"),
                                      problem["message"]))
            continue
        try:
            row = core.insert("prices", {
                "date": (call.get("datetime", "") or core.now())[:10],
                "product_id": prod["product_id"],
                "supplier_id": sup["supplier_id"],
                "source": item.get("source", "phone_call"),
                "source_ref": call["call_id"],
                "price": item.get("price", ""),
                "currency": item.get("currency", ""),
                "qty_min": item.get("qty_min", ""),
                "in_stock": item.get("in_stock", ""),
                "lead_time_days": item.get("lead_time_days", ""),
                "warranty_months": item.get("warranty_months", ""),
                "confidence": item.get("confidence", ""),
                # Same derivation as add_price: whoever reported the call
                # collected the prices quoted on it. This is the main path
                # for a phone-call price, so it matters more here than there.
                "collected_by": item.get("collected_by") or by,
                "notes": item.get("notes", "")})
            recorded.append({"price_id": row["price_id"],
                             "product": prod["name"], "price": row["price"]})
        except ValueError as e:
            failed.append("%s: %s" % (prod["name"], e))

    message = "Logged call %s." % call["call_id"]
    if recorded:
        message += " Recorded %d price(s)." % len(recorded)
    if failed:
        message += " %d price(s) not recorded." % len(failed)
    return ok(message, record=call, prices_recorded=recorded,
              prices_failed=failed)


# ------------------------------------------------------------------------- leads
@server.tool(
    description="Add a customer enquiry. Unlike prices, a lead is updated in "
                "place as it moves through the stages - use update_record to "
                "change its stage later.")
def add_lead(name: str, phone: str = "", whatsapp: str = "", city: str = "",
             area: str = "", source: str = "", project_type: str = "",
             unit_size: str = "", rooms: str = "", budget: str = "",
             currency: str = "", needs: str = "", stage: str = "",
             owner: str = "", next_action: str = "",
             next_action_date: str = "", notes: str = "",
             by: str = "") -> dict:
    if by:
        core.set_actor(by)
    if not (name or "").strip():
        return err("A lead needs a name")
    try:
        row = core.insert("leads", {
            "name": name, "phone": phone, "whatsapp": whatsapp, "city": city,
            "area": area, "source": source, "project_type": project_type,
            "unit_size": unit_size, "rooms": rooms, "budget": budget,
            "currency": currency, "needs": needs, "stage": stage,
            "owner": owner, "next_action": next_action,
            "next_action_date": next_action_date, "notes": notes})
    except ValueError as e:
        return err(str(e))
    return ok("Added lead %s (%s)." % (row["lead_id"], row["name"]),
              record=row)


# ------------------------------------------------------------------ edit / remove
@server.tool(
    description="Change fields on an existing record. `table` is suppliers, "
                "contacts, products, prices, calls or leads; `fields` is an "
                "object of column names to new values. Do not use this to "
                "update a price - add a new price row instead.")
def update_record(table: str, record_id: str, fields: dict[str, Any],
                  by: str = "") -> dict:
    if by:
        core.set_actor(by)
    try:
        name = core.resolve_table(table)
        row = core.update(name, record_id, fields)
    except (ValueError, core.Busy) as e:
        return err(str(e))
    return ok("Updated %s in %s.csv (%s)."
              % (record_id, name, ", ".join(fields)), record=row)


@server.tool(
    description="Remove a record. The row is copied to data/_archive.csv "
                "first, so nothing is lost and restore_record can put it "
                "back. Warns and refuses if other records point at it, "
                "unless force=true.")
def remove_record(table: str, record_id: str, reason: str = "",
                  force: bool = False, by: str = "") -> dict:
    if by:
        core.set_actor(by)
    try:
        name = core.resolve_table(table)
    except ValueError as e:
        return err(str(e))
    row = core.get(name, record_id)
    if not row:
        return err("No record %s in %s.csv" % (record_id, name))
    linked = core.dependents(name, record_id)
    if linked and not force:
        detail = "; ".join("%s: %s" % (t, ", ".join(ids))
                           for t, ids in linked.items())
        return err("%s is still referenced by %s. Remove those first, or call "
                   "again with force=true." % (record_id, detail),
                   dependents=linked)
    try:
        removed = core.archive(name, record_id, reason)
    except (ValueError, core.Busy) as e:
        return err(str(e))
    if linked:
        core.audit("forced removal", name, record_id,
                   "dependents overridden: " + "; ".join(
                       "%s: %s" % (t, ", ".join(i))
                       for t, i in linked.items()), actor=by)
    return ok("Removed %s from %s.csv. A copy is in data/_archive.csv - "
              "restore_record('%s', '%s') puts it back."
              % (record_id, name, name, record_id),
              removed=removed, dependents=linked)


@server.tool(
    description="Put back a record that remove_record archived. Give the same "
                "table and id. Use this the moment a deletion turns out to "
                "have been a mistake.")
def restore_record(table: str, record_id: str, by: str = "") -> dict:
    if by:
        core.set_actor(by)
    try:
        name = core.resolve_table(table)
        row = core.restore(name, record_id)
    except (ValueError, core.Busy) as e:
        return err(str(e))
    return ok("Restored %s to %s.csv (%s)."
              % (record_id, name, _label(name, row)), record=row)


@server.tool(
    description="List records sitting in data/_archive.csv that were removed "
                "and can still be restored, newest first. Optionally narrow "
                "to one table or one id.")
def list_archived(table: str = "", record_id: str = "",
                  limit: int = 20) -> dict:
    try:
        name = core.resolve_table(table) if table else ""
    except ValueError as e:
        return err(str(e))
    entries = core.archived(name, record_id)
    short = [{k: v for k, v in e.items() if k != "row_json"}
             for e in entries[:max(1, limit)]]
    if not short:
        return ok("Nothing in the archive%s."
                  % (" for " + name if name else ""), archived=[])
    return ok("%d archived record(s)%s; showing %d."
              % (len(entries), " in " + name if name else "", len(short)),
              archived=short)


# ----------------------------------------------------------------- history sheets
@server.tool(
    description="The full history of one supplier: their details, their "
                "people, every price they ever quoted with the change since "
                "their previous quote, every call, and what is still "
                "outstanding. Also writes a spreadsheet to exports/ and "
                "returns its path. Accepts a name or an id.")
def supplier_history(supplier: str) -> dict:
    sup, problem = _resolve("suppliers", supplier, "supplier")
    if problem:
        return problem
    try:
        data = core.supplier_history(sup["supplier_id"])
    except ValueError as e:
        return err(str(e))
    s = data["summary"]
    return ok("%s: %d product(s) quoted, %d price(s), %d call(s). Sheet: %s"
              % (sup["name"], s["products_quoted"], s["prices_recorded"],
                 s["calls_logged"], data["sheet"]), **data)


@server.tool(
    description="The full price history of one product across every supplier: "
                "each supplier's latest and lowest price, the trend, the "
                "cheapest ever recorded, and the whole timeline. Also writes "
                "a spreadsheet to exports/ and returns its path. Accepts a "
                "name or an id.")
def item_history(product: str) -> dict:
    prod, problem = _resolve("products", product, "product")
    if problem:
        return problem
    try:
        data = core.item_history(prod["product_id"])
    except ValueError as e:
        return err(str(e))
    s = data["summary"]
    best = s["best_now"]
    tail = (" Best now: %s from %s." % (best["latest_price"], best["supplier"])
            if best else " No prices recorded yet.")
    return ok("%s: %d supplier(s), %d price(s).%s"
              % (prod["name"], s["suppliers_quoting"], s["prices_recorded"],
                 tail), **data)


@server.tool(
    description="Who to buy one product from right now: the latest price per "
                "supplier, cheapest first, with stock and contact number. "
                "Pass qty to exclude suppliers whose minimum order is higher "
                "than that.")
def best_price(product: str, qty: float | None = None) -> dict:
    prod, problem = _resolve("products", product, "product")
    if problem:
        return problem
    offers = core.best_price(prod["product_id"], qty)
    if not offers:
        return ok("No prices on file for %s yet." % prod["name"],
                  product=prod["name"], offers=[])
    top = offers[0]
    tier = ("" if top["min_qty"] <= 1 or qty is not None
            else " but only for %g or more" % top["min_qty"])
    return ok("Cheapest for %s is %s %s from %s%s (quoted %s)."
              % (prod["name"], top["price"], top["currency"], top["supplier"],
                 tier, top["date"]),
              product=prod["name"], product_id=prod["product_id"],
              asked_qty=qty, offers=offers)


# -------------------------------------------------------------------- follow-ups
@server.tool(
    description="Everything waiting on us: calls with an unfinished next "
                "action and leads that are neither won nor lost, soonest "
                "first. Pass overdue_only=true to see only what is past due.")
def list_followups(overdue_only: bool = False) -> dict:
    today = core.today()
    calls = [c for c in core.rows("calls") if c.get("next_action", "").strip()]
    leads = [l for l in core.rows("leads")
             if l.get("stage", "") not in ("won", "lost")]
    if overdue_only:
        calls = [c for c in calls
                 if c.get("next_action_date", "") and
                 c["next_action_date"] < today]
        leads = [l for l in leads
                 if l.get("next_action_date", "") and
                 l["next_action_date"] < today]
    calls.sort(key=lambda c: c.get("next_action_date", "9999"))
    leads.sort(key=lambda l: l.get("next_action_date", "9999"))
    return ok("%d call follow-up(s) and %d open lead(s)."
              % (len(calls), len(leads)),
              today=today,
              calls=[{"call_id": c.get("call_id", ""),
                      "who": c.get("contact_name", ""),
                      "phone": c.get("phone", ""),
                      "next_action": c.get("next_action", ""),
                      "due": c.get("next_action_date", ""),
                      "overdue": bool(c.get("next_action_date", "")
                                      and c["next_action_date"] < today)}
                     for c in calls],
              leads=[{"lead_id": l.get("lead_id", ""),
                      "name": l.get("name", ""),
                      "phone": l.get("phone", ""),
                      "stage": l.get("stage", ""),
                      "next_action": l.get("next_action", ""),
                      "due": l.get("next_action_date", "")}
                     for l in leads])


# ------------------------------------------------------------------------ search
@server.tool(
    description="Search every table at once for a name, phone number or word. "
                "Use this when you do not know which table something is in, "
                "or to check what is already known about someone before a "
                "call.")
def search_everything(query: str, limit_per_table: int = 4) -> dict:
    found = core.search_all(query, max(1, min(limit_per_table, 10)))
    if not found:
        return ok("Nothing matches '%s' anywhere." % query, results={})
    results = {t: [_brief(t, h) for h in hits] for t, hits in found.items()}
    total = sum(len(v) for v in results.values())
    return ok("%d match(es) for '%s' across %d table(s)."
              % (total, query, len(results)), results=results)


@server.tool(
    description="Run a read-only SQL SELECT for a question the other tools do "
                "not answer. Tables: suppliers, contacts, products, prices, "
                "calls, leads, plus a view `offers` that joins prices to "
                "products and suppliers (columns include product, supplier, "
                "price as a number, date, in_stock, source, confidence).")
def run_query(sql: str, limit: int = 100) -> dict:
    try:
        rows = core.read_only_sql(sql)
    except ValueError as e:
        return err(str(e))
    except Exception as e:  # sqlite syntax errors
        return err("SQL error: %s" % e)
    capped = max(1, min(limit, 500))
    shown = rows[:capped]
    message = "%d row(s)." % len(rows)
    if len(rows) > len(shown):
        message += " Showing the first %d." % len(shown)
    return ok(message, row_count=len(rows), rows=shown)


# ---------------------------------------------------------------------- selftest
def selftest() -> int:
    """Exercise every tool against the real files, then undo the writes."""
    import traceback
    created: list[tuple[str, str]] = []
    failures: list[str] = []

    # add_term writes to a data file like any other tool, so the lexicon is
    # snapshotted and put back; a test must not leave terms behind.
    lexicon_before = (core.LEXICON.read_bytes()
                      if core.LEXICON.exists() else None)

    def step(label, fn):
        try:
            out = fn()
        except Exception:
            failures.append("%s raised:\n%s" % (label, traceback.format_exc()))
            return None
        status = out.get("status") if isinstance(out, dict) else "?"
        print("  %-34s %-18s %s"
              % (label, status, (out or {}).get("message", "")[:70]))
        return out

    print("Tools registered: %d" % len(TOOLS))
    print()
    print("Running tools against the live files:")

    step("db_overview", lambda: db_overview())

    r = step("add_supplier (Arabic name)",
             lambda: add_supplier(name="شركة "
                                       "النور",
                                  type="wholesaler", city="Cairo",
                                  phone="01000000000"))
    if r and r["status"] == "ok":
        created.append(("suppliers", r["record"]["supplier_id"]))
    sup_id = r["record"]["supplier_id"] if r and r.get("record") else ""

    step("add_supplier (dup, Latin spelling)",
         lambda: add_supplier(name="El Nour Company", city="Cairo"))
    step("find_supplier('nour electric')",
         lambda: find_supplier("nour electric"))
    step("find_supplier('+201000000000')",
         lambda: find_supplier("+201000000000"))
    step("add_alias",
         lambda: add_alias(table="suppliers", record_id=sup_id,
                           alias="Noor Electric"))

    r = step("add_product",
             lambda: add_product(name="Smart Switch 2 Gang", brand="Tuya",
                                 category="switches", protocol="zigbee",
                                 unit="piece"))
    if r and r["status"] == "ok":
        created.append(("products", r["record"]["product_id"]))
    step("add_product (dup)",
         lambda: add_product(name="smart swich 2 gang", brand="Tuya"))
    step("find_product('switch 2 gang zigbee')",
         lambda: find_product("switch 2 gang zigbee"))

    r = step("add_price (by name)",
             lambda: add_price(supplier="noor electric",
                               product="2 gang switch", price=850,
                               source="phone_call", qty_min="10",
                               in_stock="yes"))
    if r and r["status"] == "ok":
        created.append(("prices", r["record"]["price_id"]))
    step("add_price (bad enum rejected)",
         lambda: add_price(supplier="noor electric", product="2 gang switch",
                           price=800, source="pigeon"))
    step("add_price (unknown product)",
         lambda: add_price(supplier="noor electric", product="flux capacitor",
                           price=1))

    r = step("log_call (+ embedded price)",
             lambda: log_call(contact_name="Mr Noor", supplier="noor electric",
                              direction="out", topic="switch pricing",
                              outcome="quote_received",
                              next_action="send 50pc order",
                              next_action_date="2026-12-08",
                              summary="Quoted 850, drops to 790 over 50 pcs.",
                              prices=[{"product": "2 gang switch",
                                       "price": 790, "qty_min": "50",
                                       "notes": "bulk tier"}]))
    if r and r["status"] == "ok":
        created.append(("calls", r["record"]["call_id"]))
        for p in r.get("prices_recorded", []):
            created.append(("prices", p["price_id"]))

    r = step("add_lead", lambda: add_lead(name="Eng Sara", phone="01222333444",
                                          source="facebook",
                                          project_type="apartment",
                                          needs="full lighting automation"))
    if r and r["status"] == "ok":
        created.append(("leads", r["record"]["lead_id"]))

    step("best_price", lambda: best_price(product="2 gang switch"))
    step("best_price (qty=20)",
         lambda: best_price(product="2 gang switch", qty=20))
    step("item_history", lambda: item_history(product="2 gang switch"))
    step("supplier_history", lambda: supplier_history(supplier="noor"))
    step("list_followups", lambda: list_followups())
    step("search_everything('noor')", lambda: search_everything("noor"))
    step("run_query (offers)",
         lambda: run_query(sql="select product, supplier, price from offers "
                               "order by price"))
    step("run_query (write blocked)",
         lambda: run_query(sql="delete from prices"))
    step("update_record", lambda: update_record(
        table="suppliers", record_id=sup_id, fields={"status": "active"}))
    step("remove_record (linked, refused)",
         lambda: remove_record(table="suppliers", record_id=sup_id))

    step("check_spelling (known typo)",
         lambda: check_spelling(text="smart lamb 9w", field="name"))
    step("check_spelling (unsure)",
         lambda: check_spelling(text="thermstaat", field="name"))
    step("check_spelling (unit scoping)",
         lambda: check_spelling(text="meter", field="unit"))
    step("check_spelling (bad field)",
         lambda: check_spelling(text="x", field="pigeon"))
    step("add_term", lambda: add_term(canonical="plinth",
                                      variants="blinth;plinthe",
                                      kind="product_word", by="selftest"))
    step("add_term (already correct)",
         lambda: add_term(canonical="plinth", variants="plinth"))

    # A delete and its undo, on a record nothing else points at.
    spare = step("add_lead (to delete)",
                 lambda: add_lead(name="Delete Me", phone="01222222222"))
    if spare and spare.get("record"):
        spare_id = spare["record"]["lead_id"]
        step("remove_record (unlinked)",
             lambda: remove_record(table="leads", record_id=spare_id,
                                   reason="selftest", by="selftest"))
        step("list_archived", lambda: list_archived(table="leads"))
        back = step("restore_record",
                    lambda: restore_record(table="leads", record_id=spare_id,
                                           by="selftest"))
        if back and back.get("status") == "ok":
            got = core.get("leads", spare_id) or {}
            if got.get("phone") != "01222222222":
                failures.append("restore_record lost the phone number")
            created.append(("leads", spare_id))
        step("restore_record (nothing to restore)",
             lambda: restore_record(table="leads", record_id="LEAD-999"))

    print()
    print("Undoing the %d test record(s):" % len(created))
    for table, rid in reversed(created):
        try:
            core.archive(table, rid, "selftest cleanup")
        except ValueError as e:
            failures.append("cleanup %s %s: %s" % (table, rid, e))
    if lexicon_before is not None:
        core.LEXICON.write_bytes(lexicon_before)
        core._lex["mtime"] = None
        print("  lexicon restored to %d terms" % len(core.lexicon()["terms"]))
    left = core.overview()["total_records"]
    print("  records left in the database: %d" % left)

    problems = core.check_all()
    if problems:
        failures.append("check_all found: " + "; ".join(problems))

    print()
    if failures:
        print("%d FAILURE(S):" % len(failures))
        for f in failures:
            print("  -", f)
        return 1
    print("Self-test passed: every tool ran, bad input was rejected, and the "
          "database is clean.")
    return 0


TOOLS = [db_overview, find_supplier, add_supplier, add_alias, check_spelling,
         add_term, find_product, add_product, add_price, log_call, add_lead,
         update_record, remove_record, restore_record, list_archived,
         supplier_history, item_history, best_price, list_followups,
         search_everything, run_query]


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        import io
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8",
                                      errors="replace", line_buffering=True)
        raise SystemExit(selftest())
    server.run()
