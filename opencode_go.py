#!/usr/bin/env python3
# Сборщик расхода подписки OpenCode Go (v3).
# Добавлено к v2: привязка прогноза к расчётному периоду подписки,
# рекорды недели, чтение дневного архива (30/90 дней).
import json, os, sqlite3, time, statistics
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

SRC = "/root/limits-monitor/ocgo_usage.jsonl"
OUT = "/var/www/site/limits/opencode_go.json"
CFG = "/root/limits-monitor/dashboard.cfg.json"
ARCHIVE = "/root/limits-monitor/daily_archive.jsonl"
DAYS = 7
MSK = 3 * 3600 * 1000
TZ_MSK = timezone(timedelta(hours=3))

cfg = {"period_renew_day": 1, "period_days": 30}
try:
    cfg.update(json.load(open(CFG)))
except Exception:
    pass

now_ms = int(time.time() * 1000)
today_start = (now_ms - MSK) // 86400000 * 86400000 + MSK
win_start = today_start - (DAYS - 1) * 86400000
prev_week_start = win_start - DAYS * 86400000

def blank():
    return {"in": 0, "out": 0, "total": 0, "reqs": 0}

def add(d, r):
    n = r.get("reqs") or 1
    d["in"] += (r.get("in") or 0)
    d["out"] += (r.get("out") or 0)
    d["total"] += r.get("total") or 0
    d["reqs"] += n

today, win24, prev_week = blank(), blank(), {"in": 0, "out": 0, "total": 0, "reqs": 0, "tokens": 0}
models = defaultdict(lambda: {"count": 0, "tokens": 0, "secs": []})
lat24 = defaultdict(list)
hours = {}
days = [{"day": win_start + i * 86400000, "reqs": 0, "tokens": 0, "errs": 0} for i in range(DAYS)]
recent = []
last_ok = 0
errors_24h = 0
rec_max_tokens = None   # {model, total, ts}
rec_slowest = None      # {model, sec, ts}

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
            recent.append(r)
            if ts > now_ms - 86400000 and r.get("err"):
                errors_24h += 1
            if ts < prev_week_start:
                continue
            if ts < win_start:
                if not r.get("err"):
                    prev_week["reqs"] += 1
                    prev_week["tokens"] += r.get("total") or 0
                continue
            h = ts // 3600000 * 3600000
            cell = hours.setdefault(h, [0, 0])
            if r.get("err"):
                cell[1] += 1
                di = (ts - win_start) // 86400000
                if 0 <= di < DAYS:
                    days[di]["errs"] += 1
                continue
            cell[0] += (r.get("reqs") or 1)   # без этой строки тепловая карта была пустой
            last_ok = max(last_ok, ts)
            tot = r.get("total") or 0
            sec = r.get("sec")
            if rec_max_tokens is None or tot > rec_max_tokens["total"]:
                rec_max_tokens = {"model": r.get("model") or "?", "total": tot, "ts": ts}
            if sec is not None and (rec_slowest is None or sec > rec_slowest["sec"]):
                rec_slowest = {"model": r.get("model") or "?", "sec": sec, "ts": ts}
            if ts >= today_start:
                add(today, r)
            if ts > now_ms - 86400000:
                add(win24, r)
                if sec is not None:
                    lat24[r.get("model") or "?"].append(float(sec))
            di = (ts - win_start) // 86400000
            if 0 <= di < DAYS:
                days[di]["reqs"] += (r.get("reqs") or 1)
                days[di]["tokens"] += tot
            m = models[r.get("model") or "?"]
            m["count"] += 1
            m["tokens"] += tot
            if sec is not None:
                m["secs"].append(float(sec))
except FileNotFoundError:
    pass

hours_out = [{"h": h, "reqs": v[0], "errs": v[1]} for h, v in sorted(hours.items())]

# Раньше здесь пересчитывались запросы по state.db (api_call_count по сессиям,
# разложенный по сообщениям). Это давало завышенные числа: счётчик api_call_count
# копится за всю жизнь сессии, поэтому сессия, живущая неделю, отдавала все свои
# 300 вызовов «сегодня», а «самый загруженный час» показывал 582 запроса при
# 210 в сутки. С 12.12.2026 запросы берутся из ocgo_usage.jsonl, где они
# разложены по часам при пересборке и пишутся дельтой в реальном времени.

busiest = max(hours_out, key=lambda c: c["reqs"]) if hours_out else None

def sec_stats(arr):
    if not arr:
        return None
    return {"avg": round(statistics.mean(arr), 1), "p50": round(statistics.median(arr), 1), "n": len(arr)}

lat_out = [{"model": k, **(sec_stats(v) or {})} for k, v in lat24.items()]
lat_out = [x for x in lat_out if x.get("avg") is not None]
lat_out.sort(key=lambda x: x["avg"])

toks_days = [d["tokens"] for d in days]
reqs_days = [d["reqs"] for d in days]
avg_tok_day = round(statistics.mean(toks_days)) if any(toks_days) else 0
avg_req_day = round(statistics.mean(reqs_days), 1)
last3 = toks_days[-3:]
prev3 = toks_days[-6:-3]
if any(prev3):
    diff = statistics.mean(last3) - statistics.mean(prev3)
    trend = "up" if diff > max(1000, statistics.mean(prev3) * 0.15) else "down" if diff < -max(1000, statistics.mean(prev3) * 0.15) else "flat"
else:
    trend = "flat"

# --- расчётный период подписки ---
now_msk = datetime.now(TZ_MSK)
renew_day = int(cfg.get("period_renew_day", 1))
if renew_day <= now_msk.day:
    nxt = now_msk.replace(day=1) + timedelta(days=32)
    nxt = nxt.replace(day=min(renew_day, 28))
else:
    nxt = now_msk.replace(day=min(renew_day, 28))
renew_in_days = (nxt.date() - now_msk.date()).days
period = {
    "renew_day": renew_day,
    "renew_in_days": max(0, renew_in_days),
    "projected_until_renew": avg_tok_day * max(0, renew_in_days),
    "period_days": int(cfg.get("period_days", 30)),
    "projected_period": avg_tok_day * int(cfg.get("period_days", 30)),
}

# --- архив по дням (для 30/90) ---
archive = []
try:
    with open(ARCHIVE, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                archive.append(json.loads(line))
            except Exception:
                pass
except FileNotFoundError:
    pass
archive.sort(key=lambda a: a.get("date", ""))

out = {
    "updated": now_ms,
    "window_days": DAYS,
    "total_today": today,
    "total_24h": win24,
    "days": days,
    "models": sorted(({"model": k, "count": v["count"], "tokens": v["tokens"],
                       "avg_sec": (round(statistics.mean(v["secs"]), 1) if v["secs"] else None)}
                      for k, v in models.items()), key=lambda x: -x["count"]),
    "latency_24h": lat_out,
    "errors_24h": errors_24h,
    "last_ok": last_ok or None,
    "hours": hours_out,
    "recent": [r for r in recent[-15:]][::-1],
    "forecast": {"avg_tokens_day": avg_tok_day, "avg_reqs_day": avg_req_day,
                 "week_tokens_projected": avg_tok_day * 7, "trend": trend,
                 "days_of_data": sum(1 for d in days if d["reqs"])},
    "prev_week": ({"reqs": prev_week["reqs"], "tokens": prev_week["tokens"]}
                  if (prev_week["reqs"] or prev_week["tokens"]) else None),
    "period": period,
    "records": {
        "max_tokens_resp": rec_max_tokens,
        "slowest_resp": rec_slowest,
        "busiest_hour": ({"h": busiest["h"], "reqs": busiest["reqs"]} if busiest else None),
    },
    "archive": archive[-90:],
}
os.makedirs(os.path.dirname(OUT), exist_ok=True)
tmp = OUT + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False)
os.replace(tmp, OUT)

# публичная сводка для портфолио (агрегат, без секретов)
try:
    pub = {
        "updated": now_ms,
        "status": "ok",
        "reqs_24h": win24["reqs"],
        "tokens_24h": win24["total"],
        "errors_24h": errors_24h,
        "last_ok": last_ok or None,
        "models_active": len(out["models"]),
    }
    Path('/var/www/portfolio/bot-status.json').write_text(
        json.dumps(pub, ensure_ascii=False), encoding='utf-8')
except Exception:
    pass
print(json.dumps({"today_reqs": today["reqs"], "today_tokens": today["total"],
                  "avg_tok_day": avg_tok_day, "trend": trend,
                  "renew_in_days": period["renew_in_days"],
                  "archive_days": len(archive)}, ensure_ascii=False))
