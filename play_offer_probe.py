#!/usr/bin/env python3
"""play_offer_probe.py -- read-only Google Play subscription catalog probe.

Collects every SubscriptionOfferDetails the store returns for a candidate SKU
list, writes a hashed snapshot, and diffs it against the previous run.

NEVER calls launchBillingFlow. Never submits an order.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

DEFAULT_STORE = Path("snapshots")


# --------------------------------------------------------------------------
# candidate generation
# --------------------------------------------------------------------------
SUFFIXES = ["1month_eft", "2months_eft", "3months_eft", "4months_eft",
            "6months_eft", "9months_eft", "12months_eft", "15months_eft",
            "18months_eft", "subs_variant"]


def build_candidates(prefix: str, capacities: list, ai_entries: list) -> list:
    """Generate SKU candidates from a naming template."""
    out = []
    seen = set()

    def add(sku):
        if sku and sku not in seen:
            seen.add(sku)
            out.append(sku)

    for cap in capacities:
        add("%s.%s" % (prefix, cap))
        add("%s.%s.ai" % (prefix, cap))
        for suf in SUFFIXES:
            add("%s.%s.ai.%s" % (prefix, cap, suf))
        add("%s.play.%s.ai" % (prefix, cap))

    for sku in ai_entries:
        add(sku)

    return out


# --------------------------------------------------------------------------
# hashing / snapshot
# --------------------------------------------------------------------------
def h(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]


def normalize(rows, account: str, currency_hint: str = "") -> dict:
    """Turn raw BillingClient rows into a stable, comparable snapshot."""
    if isinstance(rows, dict):
        rows = [rows]
    offers = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        product = row.get("product") or row.get("productId")
        if not product:
            continue
        raw_offers = row.get("offers")
        if raw_offers is None:
            raw_offers = [row]
        if not raw_offers:
            offers.append({
                "product_id": product,
                "base_plan_id": None,
                "offer_id": None,
                "offer_token_hash": None,
                "no_subs_offer": True,
                "phases": [],
            })
            continue
        for off in raw_offers:
            phases = []
            for ph in off.get("phases") or []:
                try:
                    micros = int(ph.get("micros") or 0)
                except (TypeError, ValueError):
                    micros = 0
                phases.append({
                    "price_micros": micros,
                    "period": ph.get("period") or "",
                    "cycles": ph.get("cycles"),
                    "recurrence": ph.get("recur"),
                    "formatted": ph.get("formatted") or "",
                })
            token = off.get("token") or off.get("offerToken") or ""
            offers.append({
                "product_id": product,
                "base_plan_id": off.get("basePlan") or off.get("basePlanId"),
                "offer_id": off.get("offerId"),
                "offer_token_hash": h(token) if token else None,
                "phases": phases,
            })

    offers.sort(key=lambda o: (
        o["product_id"], o["base_plan_id"] or "", o["offer_id"] or "",
        o["offer_token_hash"] or "",
    ))
    return {
        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "account_hash": h(account) if account else None,
        "currency_hint": currency_hint,
        "offer_count": len(offers),
        "product_count": len({o["product_id"] for o in offers}),
        "offers": offers,
    }


# --------------------------------------------------------------------------
# metrics / reasoning
# --------------------------------------------------------------------------
MONTH_DAYS = {"P1M": 30, "P2M": 60, "P3M": 90, "P4M": 120, "P6M": 180,
              "P9M": 270, "P12M": 365, "P1Y": 365}


def period_months(period: str) -> float:
    p = (period or "").strip().upper()
    if not p:
        return 0.0
    if p in MONTH_DAYS:
        return MONTH_DAYS[p] / 30.0
    if p.startswith("P") and p.endswith("D"):
        try:
            return int(p[1:-1]) / 30.0
        except ValueError:
            return 0.0
    if p.startswith("P") and p.endswith("W"):
        try:
            return int(p[1:-1]) * 7 / 30.0
        except ValueError:
            return 0.0
    return 0.0


def recurring_micros(offer: dict) -> int:
    for ph in offer.get("phases") or []:
        if ph.get("price_micros", 0) > 0:
            return int(ph["price_micros"])
    return 0


def is_free_trial(offer: dict) -> bool:
    phases = offer.get("phases") or []
    if not phases:
        return False
    return int(phases[0].get("price_micros") or 0) == 0 and len(phases) >= 2


def metric_report(snapshot: dict) -> dict:
    offers = snapshot.get("offers") or []
    by_product = {}
    for off in offers:
        by_product.setdefault(off["product_id"], []).append(off)

    paid_prices = [recurring_micros(o) for o in offers if recurring_micros(o) > 0]
    price_span = 0.0
    if paid_prices and min(paid_prices) > 0:
        price_span = max(paid_prices) / min(paid_prices)

    free_trials = [o for o in offers if is_free_trial(o)]
    trial_months = 0.0
    for o in free_trials:
        trial_months = max(trial_months, period_months(o["phases"][0].get("period")))

    entropy = max((len(v) for v in by_product.values()), default=0)
    base_products = sorted(by_product.keys())
    cross_product = len(base_products) > 1 and len(paid_prices) > 1

    return {
        "offer_count": len(offers),
        "product_count": len(by_product),
        "offer_entropy": entropy,
        "free_phase_ratio": round(len(free_trials) / len(offers), 3) if offers else 0.0,
        "trial_length_max_months": round(trial_months, 1),
        "price_span": round(price_span, 1),
        "cross_product_upgrade": cross_product,
        "products": {k: len(v) for k, v in sorted(by_product.items())},
    }


# --------------------------------------------------------------------------
# diff
# --------------------------------------------------------------------------
def offer_key(o: dict) -> str:
    return "|".join([o["product_id"], o.get("base_plan_id") or "",
                     o.get("offer_id") or "", o.get("offer_token_hash") or ""])


def diff_snapshots(prev, cur: dict) -> dict:
    if not prev:
        return {"first_run": True, "added": [], "removed": [], "changed": []}
    prev_map = {offer_key(o): o for o in prev.get("offers") or []}
    cur_map = {offer_key(o): o for o in cur.get("offers") or []}

    added = [k for k in cur_map if k not in prev_map]
    removed = [k for k in prev_map if k not in cur_map]
    changed = []
    for k in cur_map:
        if k not in prev_map:
            continue
        a, b = prev_map[k], cur_map[k]
        pa = [(p.get("price_micros"), p.get("period"), p.get("cycles")) for p in a.get("phases") or []]
        pb = [(p.get("price_micros"), p.get("period"), p.get("cycles")) for p in b.get("phases") or []]
        if pa != pb:
            changed.append({"key": k, "before": pa, "after": pb})
    return {"first_run": False, "added": added, "removed": removed, "changed": changed}


# --------------------------------------------------------------------------
# storage
# --------------------------------------------------------------------------
def load_latest(store: Path):
    files = sorted(store.glob("snapshot-*.json"))
    if not files:
        return None
    try:
        return json.loads(files[-1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_snapshot(store: Path, snapshot: dict) -> Path:
    """Two runs inside the same second must not collide."""
    store.mkdir(parents=True, exist_ok=True)
    stamp = snapshot["captured_at"].replace(":", "").replace("-", "")
    path = store / ("snapshot-%s.json" % stamp)
    if path.exists():
        n = 2
        while True:
            candidate = store / ("snapshot-%s-%d.json" % (stamp, n))
            if not candidate.exists():
                path = candidate
                break
            n += 1
    path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


# --------------------------------------------------------------------------
# reporting
# --------------------------------------------------------------------------
def render(snapshot: dict, metrics: dict, diff: dict) -> str:
    lines = []
    lines.append("CATALOG  account=%s  currency=%s  captured=%s" % (
        snapshot.get("account_hash"), snapshot.get("currency_hint") or "?",
        snapshot.get("captured_at")))
    lines.append("  offers=%d  products=%d" % (
        snapshot.get("offer_count"), snapshot.get("product_count")))
    lines.append("")

    lines.append("DRIFT")
    if diff.get("first_run"):
        lines.append("  first run, no baseline")
    else:
        for k in diff["added"]:
            lines.append("  + %s" % k)
        for k in diff["removed"]:
            lines.append("  - %s" % k)
        for c in diff["changed"]:
            lines.append("  ~ %s" % c["key"])
            lines.append("      before=%s" % (c["before"],))
            lines.append("      after =%s" % (c["after"],))
        if not (diff["added"] or diff["removed"] or diff["changed"]):
            lines.append("  no change")
    lines.append("")

    lines.append("RISK")
    lines.append("  offer_entropy          %s" % metrics["offer_entropy"])
    lines.append("  free_phase_ratio       %s" % metrics["free_phase_ratio"])
    lines.append("  trial_length_max       %s months" % metrics["trial_length_max_months"])
    lines.append("  price_span             %sx" % metrics["price_span"])
    lines.append("  cross_product_upgrade  %s" % ("yes" if metrics["cross_product_upgrade"] else "no"))
    lines.append("")

    lines.append("QUESTIONS FOR THE BACKEND OWNER")
    lines.append("  1. Does entitlement depend on settled amount, or subscriptionState alone?")
    lines.append("  2. Is recurringPrice used anywhere as revenue?")
    lines.append("  3. On grace period, is expiryTime copied, or is a full settlement required?")
    lines.append("  4. Does the quota scale with the settled amount?")

    return "\n".join(lines)


# --------------------------------------------------------------------------
# entry
# --------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="Read-only Play subscription catalog probe")
    ap.add_argument("--store", default=str(DEFAULT_STORE), help="snapshot directory")
    ap.add_argument("--prefix", default="g1", help="SKU prefix, e.g. g1 / oai.chatgpt")
    ap.add_argument("--capacities", default="100gb,200gb,400gb,2tb,5tb,10tb,20tb,30tb",
                    help="comma separated capacity tokens")
    ap.add_argument("--extras", default="g1.ai.pro,g1.play.ai.pro,g1.20tb.v2,g1.30gb,g1.workspace_addon",
                    help="comma separated always-include SKUs")
    ap.add_argument("--rows", default="", help="path to a JSON file of raw BillingClient rows")
    ap.add_argument("--account", default="", help="account identifier (will be hashed)")
    ap.add_argument("--currency", default="", help="currency hint for the report")
    ap.add_argument("--print-candidates", action="store_true")
    args = ap.parse_args()

    capacities = [c.strip() for c in args.capacities.split(",") if c.strip()]
    extras = [s.strip() for s in args.extras.split(",") if s.strip()]
    candidates = build_candidates(args.prefix, capacities, extras)

    if args.print_candidates:
        for sku in candidates:
            print(sku)
        return 0

    if args.rows:
        try:
            rows = json.loads(Path(args.rows).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print("cannot read rows file: %s" % exc, file=sys.stderr)
            return 1
    else:
        print("No --rows supplied. Candidate list for %s:" % args.prefix)
        print("  %d SKUs, pass --print-candidates to dump them" % len(candidates))
        print("Collect rows with a BillingClient host, then re-run with --rows.")
        return 0

    snapshot = normalize(rows, args.account, args.currency)
    metrics = metric_report(snapshot)

    store = Path(args.store)
    prev = load_latest(store)
    diff = diff_snapshots(prev, snapshot)

    print(render(snapshot, metrics, diff))
    path = save_snapshot(store, snapshot)
    print("\nsaved %s" % path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
