#!/usr/bin/env python3
# Дневной архив для дашборда (крон раз в сутки, ~00:05 МСК = 21:05 UTC).
# Пишет сводку ВЧЕРАШНЕГО дня в daily_archive.jsonl (идемпотентно).
import json, os, time
from datetime import datetime, timedelta, timezone

BASE = "/root/limits-monitor"
SRC = BASE + "/ocgo_usage.jsonl"
OUT = BASE + "/daily_archive.jsonl"
MSK = 3 * 3600 * 1000
TZ_MSK = timezone(timedelta(hours=3))

now_ms = int(time.time() * 1000)
yest_start = (now_ms - MSK) // 86400000 * 86400000 + MSK - 86400000
yest_end = yest_start + 86400000
date_str = datetime.fromtimestamp(yest_start / 1000, TZ_MSK).strftime("%Y-%m-%d")

reqs = tokens = errs = 0
try:
    with open(SRC, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            ts = r.get("ts") or 0
            if not (yest_start <= ts < yest_end):
                continue
            if r.get("err"):
                errs += 1
            else:
                reqs += 1
                tokens += r.get("total") or 0
except FileNotFoundError:
    pass

free_ok = free_err = 0
try:
    usage = json.load(open("/var/www/site/limits/usage.json"))
    for d in usage.get("days", []):
        if abs(d["day"] - yest_start) < 1000:
            free_ok = d.get("free_ok", 0)
            free_err = d.get("free_err", 0)
            break
except Exception:
    pass

# идемпотентность: не дублировать дату
seen = set()
try:
    with open(OUT, encoding="utf-8") as f:
        for line in f:
            try:
                seen.add(json.loads(line).get("date"))
            except Exception:
                pass
except FileNotFoundError:
    pass
if date_str in seen:
    print("already archived:", date_str)
    raise SystemExit(0)

rec = {"date": date_str, "reqs": reqs, "tokens": tokens, "errs": errs,
       "free_ok": free_ok, "free_err": free_err}
with open(OUT, "a", encoding="utf-8") as f:
    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
print("archived:", json.dumps(rec, ensure_ascii=False))
