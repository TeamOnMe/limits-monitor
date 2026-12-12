#!/usr/bin/env python3
# Лимиты подписки OpenCode Go: официальный эндпоинт /zen/go/v1/usage.
# Отдаёт три окна (rolling 5 ч, weekly, monthly): процент расхода + время сброса.
# Пишет /var/www/site/limits/oc_limits.json и копит историю для дельт.
import json, os, re, time, urllib.request, urllib.error

OUT = "/var/www/site/limits/oc_limits.json"
HIST = "/root/limits-monitor/oc_limits_history.jsonl"
ENV = "/root/.hermes/.env"
URL = "https://opencode.ai/zen/go/v1/usage"
TIMEOUT = 20


def read_keys():
    """Все ключи OpenCode по порядку: рабочий ZEN первым, просроченный GO — вторым."""
    keys = []
    try:
        with open(ENV, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return keys
    for name in ("OPENCODE_ZEN_API_KEY", "OPENCODE_GO_API_KEY"):
        m = re.search(rf'^\s*(?:export\s+)?{name}\s*=\s*(.+)$', text, re.M)
        if m:
            keys.append((name, m.group(1).strip().strip('"').strip("'")))
    return keys


def prev():
    try:
        with open(OUT, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def deltas(usage):
    """Рост в процентных пунктах за 1 ч и за 24 ч по истории."""
    rows = []
    try:
        with open(HIST, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        pass
    except FileNotFoundError:
        pass
    now = int(time.time() * 1000)
    out = {}
    for key in ("rolling", "weekly", "monthly"):
        cur = (usage.get(key) or {}).get("percent")
        if cur is None:
            continue
        d1 = d24 = None
        for target, attr in ((now - 3600000, "d1h"), (now - 86400000, "d24h")):
            best = None
            for r in rows:
                if abs(r.get("ts", 0) - target) < 15 * 60000 and key in (r.get("pct") or {}):
                    if best is None or abs(r["ts"] - target) < abs(best["ts"] - target):
                        best = r
            if best:
                val = round(cur - best["pct"][key], 1)
                if attr == "d1h":
                    d1 = val
                else:
                    d24 = val
        out[key] = {"d1h": d1, "d24h": d24}
    return out


def main():
    keys = read_keys()
    old = prev()
    now = int(time.time() * 1000)
    payload, err = None, None

    if not keys:
        err = "не найден ключ OpenCode в /root/.hermes/.env"
    else:
        for name, key in keys:
            req = urllib.request.Request(URL, headers={
                "Authorization": "Bearer " + key,
                "Accept": "application/json",
                "User-Agent": "limits-monitor/1.0",
            })
            try:
                with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                    payload = json.loads(r.read().decode("utf-8"))
                err = None
                break
            except urllib.error.HTTPError as e:
                err = f"{name}: HTTP {e.code}"
            except Exception as e:
                err = f"{name}: {type(e).__name__}: {str(e)[:100]}"

    usage = ((payload or {}).get("usage") or {})
    result = None
    if usage.get("rolling") or usage.get("weekly") or usage.get("monthly"):
        windows = {}
        for name in ("rolling", "weekly", "monthly"):
            w = usage.get(name) or {}
            pct = w.get("percent")
            if pct is None:
                continue
            windows[name] = {
                "percent": round(float(pct), 1),
                "status": w.get("status") or "ok",
                "resetsAt": w.get("resetsAt"),
            }
        if not windows:
            err = err or "сервис вернул пустой ответ"
        else:
            result = {
                "updated": now,
                "ok": True,
                "source": URL,
                "windows": windows,
                "delta": deltas(windows),
            }
            os.makedirs(os.path.dirname(HIST), exist_ok=True)
            with open(HIST, "a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": now, "pct": {k: v["percent"] for k, v in windows.items()}}) + "\n")
            # обрезаем историю до ~60 дней
            try:
                with open(HIST, encoding="utf-8") as f:
                    lines = f.readlines()
                if len(lines) > 9000:
                    with open(HIST, "w", encoding="utf-8") as f:
                        f.writelines(lines[-9000:])
            except Exception:
                pass
    else:
        # не смогли получить — оставляем прошлые значения, но помечаем как устаревшие
        result = dict(old or {})
        result.update({"updated": now, "ok": False, "error": err or "нет данных"})
        result.setdefault("windows", {})

    if result is None:
        result = dict(old or {})
        result.update({"updated": now, "ok": False, "error": err or "нет данных"})
        result.setdefault("windows", {})

    result["checked_at"] = now
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False)
    os.replace(tmp, OUT)
    print(json.dumps({"ok": result.get("ok"), "error": result.get("error"),
                      "windows": {k: v["percent"] for k, v in result.get("windows", {}).items()}},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
