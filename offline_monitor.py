#!/usr/bin/env python3
"""离线监控：不需要登录任何账号，只用已有的商品数据跑漂移检测。

三种输入方式：
  1. --rows FILE      直接喂一份 BillingClient 导出的 JSON
  2. --catalog FILE   喂一份手写的商品目录定义（见 catalog.json）
  3. --store DIR      只看历史快照，做趋势报告

输出：新增/消失/变化的 offer，以及六项风险指标。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

PY = sys.executable
PROBE = Path(__file__).resolve().parent / "play_offer_probe.py"


def load_rows(path: str) -> list:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        return [data]
    return data


def run_probe(rows_path: str, store: str, account: str, currency: str) -> int:
    proc = subprocess.run(
        [PY, str(PROBE), "--rows", rows_path,
         "--account", account, "--currency", currency, "--store", store],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    print(proc.stdout)
    if proc.returncode != 0:
        print(proc.stderr[-600:], file=sys.stderr)
    return proc.returncode


def catalog_to_rows(catalog: dict) -> list:
    """把精简的目录定义转成 probe 认识的 rows 结构。"""
    out = []
    for item in catalog.get("products", []):
        phases = []
        for ph in item.get("phases", []):
            phases.append({
                "micros": str(int(float(ph.get("price", 0)) * 1_000_000_000)),
                "period": ph.get("period", "P1M"),
                "cycles": ph.get("cycles", 0),
                "recur": 1,
                "formatted": "%.2f %s" % (float(ph.get("price", 0)),
                                          catalog.get("currency", "")),
            })
        out.append({
            "product": item["id"],
            "offers": [{
                "basePlan": item.get("base_plan", "monthly"),
                "offerId": item.get("offer_id", ""),
                "token": item.get("token") or ("TOK_%s_%s" % (
                    item["id"], item.get("offer_id", "base"))),
                "phases": phases,
            }],
        })
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="离线订阅目录监控（无需登录）")
    ap.add_argument("--rows", help="BillingClient 导出的 JSON")
    ap.add_argument("--catalog", help="精简目录定义 JSON")
    ap.add_argument("--store", default="snapshots", help="快照目录")
    ap.add_argument("--account", default="offline", help="账号标识（会哈希）")
    ap.add_argument("--currency", default="", help="币种提示")
    args = ap.parse_args()

    if args.catalog:
        catalog = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
        rows = catalog_to_rows(catalog)
        tmp = Path(args.store) / "_converted_rows.json"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        currency = args.currency or catalog.get("currency", "")
        return run_probe(str(tmp), args.store, args.account, currency)

    if args.rows:
        currency = args.currency or ""
        return run_probe(args.rows, args.store, args.account, currency)

    print("需要 --rows 或 --catalog 之一。")
    print("样例：")
    print("  python offline_monitor.py --catalog catalog.json --store ./snapshots")
    return 2


if __name__ == "__main__":
    sys.exit(main())
