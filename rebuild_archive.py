#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Пересобрать daily_archive.jsonl из исправленного ocgo_usage.jsonl.

Нужен один раз после починки учёта (12.12.2026): в архиве лежали раздутые
цифры 23–134 млн токенов в день, потому что их посчитали по битому логу.
Счётчики бесплатных моделей (free_ok/free_err) берём из прежнего архива,
если для этой даты они были.
"""
import json, time
from collections import defaultdict
from datetime import datetime, timezone, timedelta

BASE = "/root/limits-monitor"
SRC = BASE + "/ocgo_usage.jsonl"
OUT = BASE + "/daily_archive.jsonl"
TZ = timezone(timedelta(hours=3))

old = {}
try:
    with open(OUT, encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
                old[r["date"]] = r
            except Exception:
                pass
except FileNotFoundError:
    pass

days = defaultdict(lambda: {"reqs": 0, "tokens": 0, "errs": 0})
with open(SRC, encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        d = datetime.fromtimestamp((r.get("ts") or 0) / 1000, TZ).strftime("%Y-%m-%d")
        if r.get("err"):
            days[d]["errs"] += 1
        else:
            days[d]["reqs"] += r.get("reqs") or 0
            days[d]["tokens"] += r.get("total") or 0

out = []
for d in sorted(days):
    o = old.get(d, {})
    out.append({"date": d, "reqs": days[d]["reqs"], "tokens": days[d]["tokens"],
                "errs": days[d]["errs"],
                "free_ok": o.get("free_ok", 0), "free_err": o.get("free_err", 0)})
tmp = OUT + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    for rec in out:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
import os
os.replace(tmp, OUT)
print("days=%d, last: %s" % (len(out), json.dumps(out[-1], ensure_ascii=False) if out else "—"))
