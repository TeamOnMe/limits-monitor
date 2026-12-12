#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Учёт расхода OpenCode Go (v2).

Что было сломано в v1: ключом дельты служила тройка session|model|task.
В state.db первичный ключ шире — (session_id, model, billing_provider,
billing_base_url, billing_mode, task), поэтому у одной сессии бывает несколько
строк с одинаковой тройкой (провайдер «custom» и «opencode-go», адрес со слешем
и без). Логгер брал то одну, то другую строку, сравнивал большую с маленькой и
каждые 10 минут дописывал одну и ту же разницу. Так за 5 дней накопилось
~457 млн «лишних» токенов: 25,5 млн в отчёте при реальных 2,8 млн.

Что делает v2:
- ключ дельты = весь первичный ключ + first_seen (пересозданная строка
  считается новой, а не «выросшей»);
- режим --rebuild пересобирает весь ocgo_usage.jsonl из state.db, раскладывая
  токены каждой строки по дням между first_seen и last_seen;
- в каждой записи есть src («delta» или «state.db:split») для разбора;
- страховка: прирост больше 3 млн токенов за один проход не пишется.

Запуск: python3 state_logger.py [--rebuild]
"""
import json, os, sqlite3, sys, time
from datetime import datetime, timezone, timedelta

STATE_DB = "/root/.hermes/state.db"
OUT = "/root/limits-monitor/ocgo_usage.jsonl"
SNAP = "/root/limits-monitor/state_totals.json"
TZ = timezone(timedelta(hours=3))
CUTOFF = datetime(2026, 11, 14, tzinfo=timezone.utc).timestamp()
MODE_FLAG = "/root/limits-monitor/.usage_delta_mode"
MODE = "delta2"          # версия формата снапшота; при смене — авто-пересборка
MAX_STEP = 3_000_000     # больше этого за 10 минут — сбой учёта, не пишем

KEY_FIELDS = ("session_id", "model", "billing_provider", "billing_base_url", "billing_mode", "task")

SELECT = """
  select session_id, model, billing_provider, billing_base_url, billing_mode, task,
         api_call_count, input_tokens, output_tokens, first_seen, last_seen
  from session_model_usage
  where (billing_provider = 'opencode-go'
         or billing_base_url like '%opencode.ai/zen/go%'
         or billing_provider like '%opencode%')
    and last_seen >= ?
"""


def key_of(row):
    sid, model, prov, url, mode, task, calls, tin, tout, fs, ls = row
    return "%s|%s|%s|%s|%s|%s|%s" % (sid, model, prov, url, mode, task or "", int(fs or ls or 0))


def rebuild(con):
    """Полная пересборка истории из state.db. Возвращает число записей."""
    rows = con.execute(SELECT, (CUTOFF,)).fetchall()

    # Веса по часам: сколько сообщений ассистента было у сессии в каждый час.
    # Токены длинной сессии раскладываем пропорционально сообщениям, а не
    # поровну — иначе «сегодня» у сессии с прошлой недели занижается, а тепловая
    # карта показывает весь день одной колонкой в полдень.
    weights = {}
    try:
        for sid, ts in con.execute(
                "select session_id, timestamp from messages where role='assistant' and timestamp >= ?",
                (CUTOFF,)):
            dt = datetime.fromtimestamp(float(ts), TZ)
            weights.setdefault(sid, {})
            k = (dt.date(), dt.hour)
            weights[sid][k] = weights[sid].get(k, 0) + 1
    except Exception:
        weights = {}

    old = []
    try:
        with open(OUT, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if (r.get("ts") or 0) < CUTOFF * 1000:
                    old.append(r)
    except FileNotFoundError:
        pass

    recs = list(old)
    for row in rows:
        sid, model, prov, url, mode, task, calls, tin, tout, fs, ls = row
        calls, tin, tout = calls or 0, tin or 0, tout or 0
        if calls <= 0 and tin + tout <= 0:
            continue
        fs = fs or ls or time.time()
        d0 = datetime.fromtimestamp(min(fs, ls or fs), TZ).date()
        d1 = datetime.fromtimestamp(max(fs, ls or fs), TZ).date()
        ndays = max(1, (d1 - d0).days + 1)
        span = [d0 + timedelta(days=i) for i in range(ndays)]
        w = weights.get(sid) or {}
        slot_keys = [k for k in w if k[0] in span]
        if not slot_keys:
            slot_keys = [(d, 12) for d in span]
            slots = {k: 1 for k in slot_keys}
        else:
            slots = {k: w[k] for k in slot_keys}
        wsum = float(sum(slots.values())) or 1.0
        for (day, hour), share in slots.items():
            part = share / wsum
            ts = int(datetime(day.year, day.month, day.day, hour, 0, tzinfo=TZ).timestamp() * 1000)
            recs.append({
                "ts": ts, "model": model or "?",
                "in": round(tin * part), "out": round(tout * part),
                "total": round((tin + tout) * part),
                "reqs": round(calls * part) if calls else 0,
                "sec": None, "window": 0, "src": "state.db:split",
                "pid": prov or "",
            })
    recs.sort(key=lambda r: r["ts"])

    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, OUT)

    snap = {"v": MODE, "keys": {}, "ts": int(time.time() * 1000)}
    for row in rows:
        sid, model, prov, url, mode, task, calls, tin, tout, fs, ls = row
        snap["keys"][key_of(row)] = [calls or 0, tin or 0, tout or 0]
    tmp = SNAP + ".tmp"
    with open(tmp, "w") as f:
        json.dump(snap, f)
    os.replace(tmp, SNAP)
    open(MODE_FLAG, "w").write(MODE + "\n")
    return len(recs), len(rows)


def main():
    con = sqlite3.connect(f"file:{STATE_DB}?mode=ro", uri=True)

    need_rebuild = "--rebuild" in sys.argv
    if not need_rebuild:
        try:
            need_rebuild = open(MODE_FLAG).read().strip() != MODE
        except FileNotFoundError:
            need_rebuild = True

    if need_rebuild:
        n, nrows = rebuild(con)
        con.close()
        print("rebuild: records=%d rows=%d" % (n, nrows))
        return

    try:
        snap = json.load(open(SNAP))
        if snap.get("v") != MODE:
            raise ValueError
    except Exception:
        snap = {"v": MODE, "keys": {}}
    keys = snap.setdefault("keys", {})
    now_ms = int(time.time() * 1000)

    rows = con.execute(SELECT, (CUTOFF,)).fetchall()
    con.close()

    new = []
    for row in rows:
        k = key_of(row)
        cur = [row[6] or 0, row[7] or 0, row[8] or 0]
        prev = keys.get(k)
        if prev is None:
            d = cur                    # новая строка (или пересозданная)
        else:
            d = [max(0, cur[i] - prev[i]) for i in range(3)]
        keys[k] = cur
        if d[1] + d[2] > MAX_STEP:
            d = [0, 0, 0]              # страховка: столько за 10 минут не бывает
        if d[1] + d[2] > 0:
            new.append({"ts": now_ms, "model": row[1] or "?",
                        "in": d[1], "out": d[2], "total": d[1] + d[2],
                        "reqs": d[0], "sec": None, "window": 600, "src": "delta"})

    snap["ts"] = now_ms
    if new:
        with open(OUT, "a", encoding="utf-8") as f:
            for r in new:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    tmp = SNAP + ".tmp"
    with open(tmp, "w") as f:
        json.dump(snap, f)
    os.replace(tmp, SNAP)
    print("delta: records=%d" % len(new))


if __name__ == "__main__":
    main()
