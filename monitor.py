#!/usr/bin/env python3
"""Play 订阅目录监控 —— 独立可运行版

不需要登录任何账号，不需要 adb，不需要云机。
输入一份商品清单，输出风险报告 + 漂移检测。

用法：
    python monitor.py                         # 用内置目录跑一次
    python monitor.py --catalog my.json       # 用你自己的目录
    python monitor.py --watch 300             # 每 300 秒跑一次
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# ------------------------------------------------------------------ 配置
BASE = Path(__file__).resolve().parent
STORE = BASE / "snapshots"

# 2026-12-08 云机实测的 Google One 目录（HK$ 计价）
BUILTIN = {
    "currency": "HKD",
    "source": "Google One 实测 2026-12-08",
    "products": [
        {"id": "g1.30gb", "base_plan": "monthly", "offer_id": "",
         "phases": [{"price": 15, "period": "P1M", "cycles": 0}]},
        {"id": "g1.2tb", "base_plan": "monthly", "offer_id": "1month_eft",
         "phases": [{"price": 0, "period": "P1M", "cycles": 1},
                    {"price": 79, "period": "P1M", "cycles": 0}]},
        {"id": "g1.2tb.ai", "base_plan": "monthly", "offer_id": "6months_eft",
         "phases": [{"price": 0, "period": "P6M", "cycles": 1},
                    {"price": 158, "period": "P1M", "cycles": 0}]},
        {"id": "g1.20tb.v2", "base_plan": "monthly", "offer_id": "",
         "phases": [{"price": 799, "period": "P1M", "cycles": 0}]},
        {"id": "g1.ai.pro", "base_plan": "monthly", "offer_id": "",
         "phases": [{"price": 1588, "period": "P1M", "cycles": 0}]},
    ],
}


# ------------------------------------------------------------------ 工具
def h(v: str) -> str:
    return "sha256:" + hashlib.sha256(v.encode()).hexdigest()[:32]


def period_months(p: str) -> float:
    p = (p or "").upper()
    table = {"P1M": 1, "P2M": 2, "P3M": 3, "P4M": 4, "P6M": 6, "P9M": 9,
             "P12M": 12, "P1Y": 12, "P18M": 18}
    if p in table:
        return float(table[p])
    if p.startswith("P") and p.endswith("D"):
        try:
            return int(p[1:-1]) / 30.0
        except ValueError:
            return 0.0
    return 0.0


def money(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


# ------------------------------------------------------------------ 归一化
def normalize(catalog: dict, account: str = "offline") -> dict:
    offers = []
    for item in catalog.get("products", []):
        phases = []
        for ph in item.get("phases", []):
            phases.append({
                "price": money(ph.get("price")),
                "period": ph.get("period", "P1M"),
                "cycles": ph.get("cycles", 0),
            })
        token_seed = "%s|%s|%s" % (item["id"], item.get("base_plan", ""),
                                   item.get("offer_id", ""))
        offers.append({
            "product_id": item["id"],
            "base_plan_id": item.get("base_plan", "monthly"),
            "offer_id": item.get("offer_id", ""),
            "offer_token_hash": h(token_seed),
            "phases": phases,
        })
    offers.sort(key=lambda o: (o["product_id"], o["base_plan_id"], o["offer_id"]))
    return {
        "captured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "account_hash": h(account),
        "currency": catalog.get("currency", ""),
        "source": catalog.get("source", ""),
        "offer_count": len(offers),
        "product_count": len({o["product_id"] for o in offers}),
        "offers": offers,
    }


# ------------------------------------------------------------------ 指标
def metrics(snap: dict) -> dict:
    offers = snap["offers"]
    by_product: dict[str, list] = {}
    for o in offers:
        by_product.setdefault(o["product_id"], []).append(o)

    paid = [o["phases"][-1]["price"] for o in offers if o["phases"]
            and o["phases"][-1]["price"] > 0]

    free_trials = [o for o in offers
                   if len(o["phases"]) >= 2 and o["phases"][0]["price"] == 0]

    trial_max = 0.0
    for o in free_trials:
        trial_max = max(trial_max, period_months(o["phases"][0]["period"]))

    span = (max(paid) / min(paid)) if len(paid) >= 2 and min(paid) > 0 else 0.0
    min_charge = min(paid) if paid else 0.0

    return {
        "offer_count": len(offers),
        "product_count": len(by_product),
        "offer_entropy": max((len(v) for v in by_product.values()), default=0),
        "free_phase_ratio": round(len(free_trials) / len(offers), 3) if offers else 0.0,
        "trial_length_max_months": round(trial_max, 1),
        "price_span": round(span, 1),
        "cross_product_upgrade": len(by_product) > 1 and len(paid) > 1,
        "lowest_paid": min_charge,
        "highest_paid": max(paid) if paid else 0.0,
    }


def oracle_gap(m: dict) -> float:
    """目录价 / 后端能接受的最低实收价。

    没有后端信息时按最坏情况估计：若后端只看 subscriptionState，
    一笔 0 元试用即可拿到全量权益，缺口取价格跨度。
    """
    if m["lowest_paid"] <= 0 or m["highest_paid"] <= 0:
        return 0.0
    return round(m["highest_paid"] / m["lowest_paid"], 1)


def verdict(gap: float):
    if gap >= 100:
        return "HIGH", "结构性缺口明显：一笔小额付款可换走全量权益"
    if gap >= 20:
        return "MEDIUM", "存在缺口：需要后端配合检查"
    if gap > 0:
        return "LOW", "缺口较小"
    return "UNKNOWN", "数据不足"


# ------------------------------------------------------------------ 漂移
def key(o: dict) -> str:
    return "|".join([o["product_id"], o["base_plan_id"], o["offer_id"]])


def diff(prev, cur):
    if not prev:
        return {"first": True, "added": [], "removed": [], "changed": []}
    pm = {key(o): o for o in prev["offers"]}
    cm = {key(o): o for o in cur["offers"]}
    added = [k for k in cm if k not in pm]
    removed = [k for k in pm if k not in cm]
    changed = []
    for k in cm:
        if k not in pm:
            continue
        a = [(p["price"], p["period"], p["cycles"]) for p in pm[k]["phases"]]
        b = [(p["price"], p["period"], p["cycles"]) for p in cm[k]["phases"]]
        if a != b:
            changed.append({"key": k, "before": a, "after": b})
    return {"first": False, "added": added, "removed": removed, "changed": changed}


# ------------------------------------------------------------------ 存储
def latest(store: Path):
    files = sorted(store.glob("snap-*.json"))
    if not files:
        return None
    try:
        return json.loads(files[-1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save(store: Path, snap: dict) -> Path:
    store.mkdir(parents=True, exist_ok=True)
    stamp = snap["captured_at"].replace(":", "").replace("-", "")
    p = store / ("snap-%s.json" % stamp)
    n = 2
    while p.exists():
        p = store / ("snap-%s-%d.json" % (stamp, n))
        n += 1
    p.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


# ------------------------------------------------------------------ 报告
def render(snap, m, gap, d, level, note) -> str:
    L = []
    L.append("=" * 62)
    L.append("  Play 订阅目录监控报告")
    L.append("=" * 62)
    L.append("数据源    %s" % (snap.get("source") or "-"))
    L.append("采集时间  %s" % snap["captured_at"])
    L.append("币种      %s" % (snap.get("currency") or "-"))
    L.append("商品数    %d    offer 数 %d" % (snap["product_count"], snap["offer_count"]))
    L.append("")

    L.append("-- 漂移 --")
    if d["first"]:
        L.append("  首次运行，无基线")
    else:
        for k in d["added"]:
            L.append("  + 新增  %s" % k)
        for k in d["removed"]:
            L.append("  - 消失  %s" % k)
        for c in d["changed"]:
            L.append("  ~ 变化  %s" % c["key"])
            L.append("      前：%s" % (c["before"],))
            L.append("      后：%s" % (c["after"],))
        if not (d["added"] or d["removed"] or d["changed"]):
            L.append("  无变化")
    L.append("")

    L.append("-- 风险指标 --")
    L.append("  oracle_gap             %-8s %s" % (gap, level))
    L.append("  price_span             %-8s 最高档/最低档" % m["price_span"])
    L.append("  cross_product_upgrade  %-8s 档位是否拆成独立商品"
             % ("yes" if m["cross_product_upgrade"] else "no"))
    L.append("  trial_length_max       %-8s 最长免费试用（月）" % m["trial_length_max_months"])
    L.append("  free_phase_ratio       %-8s 带免费入口的 offer 占比" % m["free_phase_ratio"])
    L.append("  offer_entropy          %-8s 单商品下最多 offer 数" % m["offer_entropy"])
    L.append("")
    L.append("  最低付费档  %.2f %s" % (m["lowest_paid"], snap.get("currency", "")))
    L.append("  最高付费档  %.2f %s" % (m["highest_paid"], snap.get("currency", "")))
    L.append("")

    L.append("-- 判读 --")
    L.append("  %s" % note)
    L.append("")
    L.append("-- 需要向后端确认的四件事 --")
    L.append("  1. 权益发放看实收金额，还是只看订阅状态？")
    L.append("  2. recurringPrice 有没有被当成营收？")
    L.append("  3. 宽限期是照抄 expiryTime，还是要求结清全款？")
    L.append("  4. 配额是否按实付金额缩放？")
    L.append("=" * 62)
    return "\n".join(L)


# ------------------------------------------------------------------ 入口
def run_once(catalog: dict, store: Path, account: str, quiet=False) -> int:
    snap = normalize(catalog, account)
    m = metrics(snap)
    gap = oracle_gap(m)
    level, note = verdict(gap)
    prev = latest(store)
    d = diff(prev, snap)
    if not quiet:
        print(render(snap, m, gap, d, level, note))
    p = save(store, snap)
    if not quiet:
        print("\n快照已存 %s" % p)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Play 订阅目录监控（无需登录）")
    ap.add_argument("--catalog", help="商品目录 JSON")
    ap.add_argument("--store", default=str(STORE))
    ap.add_argument("--account", default="offline")
    ap.add_argument("--watch", type=int, default=0,
                    help="每隔 N 秒跑一次")
    args = ap.parse_args()

    if args.catalog:
        catalog = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
    else:
        catalog = BUILTIN

    store = Path(args.store)

    if args.watch > 0:
        while True:
            os.system("cls" if os.name == "nt" else "clear")
            run_once(catalog, store, args.account)
            print("\n下次运行：%d 秒后  (Ctrl-C 退出)" % args.watch)
            time.sleep(args.watch)
        return 0

    return run_once(catalog, store, args.account)


if __name__ == "__main__":
    sys.exit(main())
