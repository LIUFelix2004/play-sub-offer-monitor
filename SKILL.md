---
name: play-sub-offer-monitor
description: Monitor Google Play subscription offer catalogs (read-only), diff snapshots over time, and score each product for structural risk (hidden offers, free-trial branches, cross-product upgrade freedom, price gaps). Works offline from a catalog JSON — no account login required. Use when auditing Play subscription configuration, tracking when offers appear or get pulled, or assessing whether a pricing/entitlement backend has a gap between catalog price and the lowest price it would accept.
---

# Play Subscription Offer Monitor

Read-only surveillance of a Google Play subscription catalog. It answers three
questions and never buys anything:

1. Did a new offer appear? (discovery)
2. Did an existing offer change or disappear? (drift)
3. Does this catalog's shape leave a gap between catalog price and the lowest
   price a backend would accept? (structural risk)

**Hard rule: this skill never calls `launchBillingFlow`, never submits an order,
and never touches a payment instrument.** It only reads offer metadata. Discovery
and exploitation are different activities, and keeping them apart is what lets
this run on a schedule without supervision.

---

## Quick start (no login needed)

```bash
python monitor.py                      # run once with the built-in catalog
python monitor.py --catalog my.json    # your own catalog
python monitor.py --watch 3600         # re-run every hour
```

Windows users can double-click `启动监控.bat` for a menu-driven interface.

Output looks like this:

```
==============================================================
  Play 订阅目录监控报告
==============================================================
币种      HKD
商品数    5    offer 数 5

-- 风险指标 --
  oracle_gap             105.9    HIGH
  price_span             105.9    最高档/最低档
  cross_product_upgrade  yes      档位是否拆成独立商品
  trial_length_max       6.0      最长免费试用（月）
  free_phase_ratio       0.4      带免费入口的 offer 占比
==============================================================
```

---

## Why no login is required

Offers are delivered **per account by the store backend** — there is no local
cache. So fetching the real `offerToken` list needs a signed-in account.

But monitoring does not need tokens. It needs the **shape** of the catalog:
which tiers exist, how prices are distributed, which carry free entries. That
is fully computable from a product list, and a product list can come from:

- a previous capture
- a colleague's export
- a public pricing page
- your own probe run, when an account is available

That separation is the point: **the monitor is a tool, not a script tied to one
account.**

---

## Architecture

Three layers. Each is useful alone; together they produce a decision.

```
Layer 1  COLLECT   get the offer list (probe, export, or hand-written JSON)
Layer 2  DIFF      compare against the previous snapshot
Layer 3  REASON    score for structural risk; verdict + numbers, never a recipe
```

---

## Layer 1 — Collect

### Option A: hand-written catalog (simplest)

If you already know the tiers, just write them down:

```json
{
  "currency": "HKD",
  "products": [
    {
      "id": "g1.2tb",
      "base_plan": "monthly",
      "offer_id": "1month_eft",
      "phases": [
        {"price": 0,  "period": "P1M", "cycles": 1},
        {"price": 79, "period": "P1M", "cycles": 0}
      ]
    }
  ]
}
```

- `price` in whole currency units
- `period` as ISO 8601: `P1M`, `P6M`, `P12M`, `P1Y`
- `cycles`: `1` = charged once, `0` = recurring
- a `0` price on `phases[0]` with `cycles: 1` is a free-trial branch

### Option B: probe a live catalog

When an account is available, `queryProductDetailsAsync` returns every
`SubscriptionOfferDetails` under each product. Two viable hosts:

| Host | How | Caveat |
|---|---|---|
| Target app process (Frida) | Attach, `DexClassLoader` the billing AAR, build a client | Host must tolerate large-process injection |
| Minimal host APK | Your own APK declaring `com.android.vending.BILLING` | New process must be able to start on the device |

Feed it a **list**, not one ID at a time — one call returns all of them.

Candidate generation follows the catalog's naming template, learned from a SKU
you can already see:

```
<prefix>.<capacity>                      base tier
<prefix>.<capacity>.ai                   AI attached to that capacity
<prefix>.<capacity>.ai.<N>months_eft     N-month free trial branch
<prefix>.play.<capacity>.ai              channel variant
<prefix>.<capacity>.ai.subs_variant      variant supply
```

Always include duration-suffixed variants (`1/2/3/4/6/9/12/15/18months_eft`).
The `eft` suffix means *extended free trial* — a branch created for a campaign.
Campaigns end; branches usually do not get cleaned up.

If attaching to a running process, load the billing dex **from that process's
own `code_cache`**, not from `/data/local/tmp` — SELinux denies the latter with
`EACCES` on a hardened image.

---

## Layer 2 — Diff

| Change | Meaning | Priority |
|---|---|---|
| Offer appeared | New surface; a campaign started or a branch got added | High |
| Offer disappeared | Closure; confirm it is really gone | Medium |
| Price / period changed | Config drift; may widen or narrow the gap | High |

**Distinguish "front-end button removed" from "base plan deactivated."**
Removing a UI entry point changes nothing at the Billing layer. Only
`Deactivate Base Plan` removes the offer from query results. If a SKU vanishes
from your probe but the app still shows an upgrade button, someone shut the
wrong door.

---

## Layer 3 — Reason

### Metrics

| Metric | Formula | Reads as |
|---|---|---|
| `offer_entropy` | offers under one `product_id` | higher = messier config |
| `free_phase_ratio` | offers with `phases[0].price == 0` / total | free-trial surface |
| `trial_length_max` | longest trial in months | jump-pad window |
| `price_span` | max tier price / min tier price | upper bound on leverage |
| `cross_product_upgrade` | tiers under different `product_id`? | if yes, client picks replacement mode |
| `oracle_gap` | catalog price / lowest acceptable settled amount | **the headline number** |

### `oracle_gap` — the one that matters

```
oracle_gap = catalog_price / lowest_acceptable_settled_amount
```

This measures a property of the **backend**, not the catalog: what is the
smallest settled amount after which the backend still grants full entitlement?

| `oracle_gap` | Reading |
|---|---|
| `< 5` | healthy: backend reconciles against settled amount |
| `5 – 100` | worth a look: partial reconciliation |
| `> 100` | structural gap: a small payment buys a full entitlement |

---

## Structural flags

Flag, do not exploit. Each flag is a question for the backend owner.

- **Cross-product tiers** — different `product_id`s let the client choose
  `replacementMode`; same-tier `basePlanId`s do not.
- **Free-trial branch on a high-value tier** — a `0` phase on the entry SKU is
  a jump pad.
- **`recurringPrice` used as revenue** — it is *always* the future list price;
  it reflects neither proration, promotion, nor upgrade charges.
- **`expiryTime` treated as authority** — on payment failure the state machine
  enters grace period and Google **moves `expiryTime` forward** to the end of
  it. A backend that copies the field grants paid entitlement for unpaid days.
  Truncating with `min(expiryTime, N days)` does not help: the moved date
  already sits inside N days.
- **Grace period granted unconditionally** — the correct discriminator is
  whether any full-price cycle ever settled. Compare
  `lineItems[0].latestSuccessfulOrderId` against `orders.get`; if the last
  successful order is the tiny proration charge, no full cycle ever settled.

---

## Reference: replacement modes

| Value | Constant | Semantics |
|---|---|---|
| 1 | `WITH_TIME_PRORATION` | leftover time credited as time on the new tier |
| 2 | `CHARGE_PRORATED_PRICE` | settle the net difference for the remaining period |
| 3 | `WITHOUT_PRORATION` | switch immediately, no charge |
| 4 | `CHARGE_FULL_PRICE` | charge the full new price, defer leftover value |
| 5 | `DEFERRED` | move the charge to the next cycle |

Rule that generates most of the surface: **within one `product_id` the
replacement mode is fixed by console configuration and a client-supplied mode
is rejected. Across independent `product_id`s the client may choose.** Hence
`cross_product_upgrade` in the metrics.

---

## Reconciling real settled money

When the question is "did this person actually pay", two calls answer it:

```
GET .../purchases/subscriptionsv2/tokens/{token}   -> lineItems[0].latestSuccessfulOrderId
GET .../orders/{orderId}                           -> lineItems[].total, .tax, orderDetails.taxInclusive
```

Three traps that cause wrong answers:

1. **`recurringPrice` is not revenue.** It is the list price for the next cycle.
2. **`Money` is `units` (whole) + `nanos` (10^-9).** Proto3 JSON omits `units`
   when it is `0`, so parse with a `0` default rather than assuming the key.
   Client-side `getPriceAmountMicros()` is `10^-6` — a different scale.
3. **Tax inclusion varies by region.** `orderDetails.taxInclusive` is the
   switch. US/CA list prices are pre-tax (`total - tax`); EU/UK/JP list prices
   already include tax (use `total` directly). Subtracting tax unconditionally
   under-counts every European customer and produces false alarms.

---

## Scheduling

Daily or weekly is enough — catalogs change on campaign timescales, not minute
timescales. Keep every snapshot; the value is in the series, not one reading.

Run `probe` (Option B) only against accounts you control. The offline monitor
(Option A) has no such constraint — it reads a file.
