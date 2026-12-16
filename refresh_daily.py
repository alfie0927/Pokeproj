"""Daily job: snapshot UK listings for every followed card (priority order, within the Browse budget),
then check which of their tracked listings sold.
Run: .venv\\Scripts\\python refresh_daily.py   (schedule it — see README). Needs eBay production keys in secrets."""
import json
import os
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sec = ROOT / ".streamlit" / "secrets.toml"
if sec.exists():
    with open(sec, "rb") as f:
        os.environ.update({k: str(v) for k, v in tomllib.load(f).items() if not isinstance(v, dict)})

from core import catalog, db, ebay, ev, prices  # noqa: E402


def seed_followed():
    """Make sure every card worth following is in `followed` (see prices.follow for priorities)."""
    for r in db.q("SELECT card_key, name FROM watch"):
        prices.follow(r["card_key"], 3, "watched", r["name"])
    for r in db.q("SELECT data_json FROM drafts WHERE status IN ('draft', 'accepted', 'posted')"):
        d = json.loads(r["data_json"])
        if d.get("card_key"):
            prices.follow(d["card_key"], 3, "draft / listing", d.get("name"), d.get("number"))
    for s in ev.load_sets():                      # data/sets.toml hit cards (sealed EV)
        for rarity in s["rates"]:
            for b in catalog.cards_by_rarity(s["lang"], s["id"], rarity):
                prices.follow(f"{s['lang']}:{b['id']}", 1, "sets.toml hit card")
    # cards tracked before following existed: added once, then they age out unless seen again
    db.run("""INSERT OR IGNORE INTO followed (card_key, lang, card_id, priority, last_seen, reason)
              SELECT DISTINCT card_key, substr(card_key, 1, instr(card_key, ':') - 1),
                     substr(card_key, instr(card_key, ':') + 1), 1, ?, 'tracked before'
              FROM tracked WHERE card_key LIKE 'en:%' OR card_key LIKE 'ja:%'""",
           (datetime.now(timezone.utc).isoformat(),))


def main():
    """Every step runs on its own: one that fails is logged and the rest still run. A summary (with any errors) is
    kept in the setting 'daily_last' for the app's sidebar, and errors pop up as a Windows notification."""
    from core import deals, labels, listing, sheet
    errors, lines = [], []

    def step(name, fn, show=lambda r: r):
        try:
            r = fn()
            msg = show(r)
            if msg:
                lines.append(f"{name}: {msg}")
                print(f"{name}: {msg}", file=sys.stderr)
            return r
        except Exception as e:
            errors.append(f"{name}: {str(e)[:300]}")
            print(f"{name} FAILED: {e}", file=sys.stderr)

    def errs(r):   # (…, errors) results: errors count as this step's errors
        if r and r[-1]:
            errors.extend(r[-1] if isinstance(r[-1], list) else [r[-1]])
        return r

    signed_in = bool(os.environ.get("EBAY_REFRESH_TOKEN") or db.setting("ebay_refresh_token"))
    step("followed cards", seed_followed, lambda r: None)
    plan = step("refresh plan", prices.refresh_plan, lambda r: f"{len(r)} followed cards due") or []
    before = prices.calls_today()
    if not db.setting("search_listing_only"):
        step("price refresh", lambda: prices.refresh_followed(plan, max_calls=int(0.4 * db.setting("browse_budget"))),
             lambda r: f"{r.get('cards')} cards refreshed")
    step("condition prices", prices.refresh_condition_mults, lambda r: f"{r[1]} cards")
    if signed_in:
        step("sales, refunds and returns", prices.sync_own_sales, lambda r: f"{r} card(s) updated")
        step("relist cancelled orders", lambda: errs(listing.relist_due()), lambda r: f"{r[0]} relisted")
        step("postage / Best Offer check", lambda: errs(listing.tidy_live_offers(send=True)),
             lambda r: f"{len(r[0])} listing(s) fixed")
        if db.setting("watcher_offers_auto"):
            step("weekly price drops / offers", lambda: errs(listing.markdowns(send=True)), lambda r: f"{r[1]} done")
        step("cheapest under £5", lambda: errs(listing.cheapest_under(send=True)), lambda r: f"{len(r[0])} repriced")
        if db.setting("thank_buyers_auto"):
            step("thank-you messages", lambda: errs(listing.thank_buyers(send=True)), lambda r: f"{r[1]} sent")
        if db.setting("feedback_auto"):
            step("feedback for buyers", lambda: errs(listing.leave_feedback(send=True)), lambda r: f"{r[1]} left")
        step("buyer questions", listing.check_questions, lambda r: f"{len(r)} unanswered")
        step("listing views", lambda: __import__("core.traffic", fromlist=["x"]).refresh(), lambda r: r)

        def patterns():   # which kinds of card sell: a pattern that is new since yesterday pops up as a notification
            from core import insights
            new = insights.daily()
            if new:
                deals.notify("PokéProj: new selling pattern", "; ".join(new[:2]))
            return new
        step("search positions", lambda: __import__("core.rank", fromlist=["x"]).refresh(), lambda r: r)
        step("shop statistics", patterns, lambda r: f"{len(r)} new pattern(s)" + (": " + "; ".join(r) if r else ""))
    else:
        errors.append("not signed in to eBay: sales, price drops and messages skipped (run get_ebay_token.py)")
    if db.setting("label_auto"):
        step("labels", labels.check, lambda r: f"{r} emailed")
    step("spreadsheet", sheet.sync_quiet, lambda r: r or "off")

    def learn_run():
        from core import learn
        return learn.run()
    step("learning from posts", learn_run)
    if not db.setting("search_listing_only"):
        step("sealed products", lambda: ev.refresh_all(progress=lambda i, n, name: None), lambda r: f"{r} set(s)")
    lines.append(f"eBay searches used: {prices.calls_today() - before}")
    now = datetime.now(timezone.utc).isoformat()
    db.set_setting("daily_last", {"at": now, "errors": errors, "lines": lines})
    db.set_setting("last_refresh", now)
    if errors:
        deals.notify(f"PokéProj morning run: {len(errors)} problem(s)", errors[0][:200])


if __name__ == "__main__":
    main()
