#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Сторож сайтов: раз в 15 минут проверяет адреса и пишет в Telegram
только когда что-то сломалось или починилось (без ежечасного шума).

Проверяет: код ответа, время ответа и что службы на сервере живы.
401/403 считаются нормой для страниц за паролем.
Состояние — /root/limits-monitor/uptime_state.json.
Повторное напоминание о всё ещё лежащем сайте — раз в 6 часов.
"""
import json, os, socket, ssl, time, urllib.request, urllib.error
from datetime import datetime, timedelta, timezone

BASE = "/root/limits-monitor"
STATE = BASE + "/uptime_state.json"
ENV = "/root/.hermes/.env"
TZ = timezone(timedelta(hours=3))
TIMEOUT = 20
REPEAT_AFTER = 6 * 3600      # напоминать о простое не чаще, чем раз в 6 ч
SLOW_S = 8.0                 # дольше — помечаем «медленно» в сообщении

SITES = [
    ("Магазин «Диантус»", "https://diantus.mooo.com/", (200,)),
    ("Калейд", "https://diantus.mooo.com/caleido/", (200,)),
    ("Свадьба", "https://diantus.mooo.com/svadba/", (200,)),
    ("Свадьба · форма ответов", "https://diantus.mooo.com/svadba/api/stats", (200,)),
    ("Наш день", "https://diantus.mooo.com/den/", (200,)),
    ("Обучение", "https://diantus.mooo.com/learn/", (200,)),
    ("Портфолио", "https://tfportfolio.mooo.com/", (200,)),
    ("Столярка", "https://stolyarka52.ru/", (200,)),
]
AUTH_SITES = [
    ("Лимиты (панель)", "https://diantus.mooo.com/limits/"),
    ("Триаж (панель)", "https://diantus.mooo.com/triage/"),
]
SERVICES = ["nginx", "nash-den", "svadba-rsvp", "triage-web"]


def env(name):
    try:
        for line in open(ENV, encoding="utf-8"):
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return ""


def tg(text):
    token = env("TELEGRAM_BOT_TOKEN")
    chat = env("TELEGRAM_HOME_CHANNEL")
    if not token or not chat:
        return False
    req = urllib.request.Request(
        "https://api.telegram.org/bot%s/sendMessage" % token,
        data=json.dumps({"chat_id": chat, "text": text}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}").get("ok", False)
    except Exception:
        return False


def check(url, allowed):
    t0 = time.time()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "uptime-monitor/1.0"})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, str(e)[:80]), time.time() - t0
    if allowed == "any":
        ok = code < 500
    else:
        ok = code in allowed
    return ok, "HTTP %s" % code, time.time() - t0


def svc(name):
    rc = os.system("systemctl is-active --quiet %s" % name)
    return rc == 0


now = time.time()
try:
    state = json.load(open(STATE))
except Exception:
    state = {"checks": {}, "services": {}}
checks = state.setdefault("checks", {})
svcs = state.setdefault("services", {})

problems, fixes, still = [], [], []

for name, url, allowed in SITES:
    ok, detail, secs = check(url, allowed)
    prev = checks.get(url) or {}
    was = prev.get("ok")
    slow = secs > SLOW_S
    if not ok:
        if was is not False or now - (prev.get("since_alert") or 0) > REPEAT_AFTER:
            problems.append("🔴 %s не открывается — %s (с %s)"
                            % (name, detail, datetime.fromtimestamp(now, TZ).strftime("%H:%M")))
            prev["since_alert"] = now
        else:
            still.append(name)
        prev["since"] = prev.get("since") or now
        prev["ok"] = False
    else:
        if was is False:
            mins = int((now - (prev.get("since") or now)) / 60)
            fixes.append("🟢 %s снова работает (простой %d мин, сейчас %.1f с)" % (name, mins, secs))
        prev["ok"] = True
        prev["since"] = now
        prev.pop("since_alert", None)
    prev["detail"] = detail
    prev["secs"] = round(secs, 1)
    prev["at"] = now
    checks[url] = prev

for name, url in AUTH_SITES:
    ok, detail, secs = check(url, "any")
    prev = checks.get(url) or {}
    was = prev.get("ok")
    if not ok:
        if was is not False:
            problems.append("🔴 Панель не отвечает: %s — %s" % (name, detail))
        prev["ok"] = False
    else:
        if was is False:
            fixes.append("🟢 Панель снова доступна: %s" % name)
        prev["ok"] = True
    prev["detail"], prev["at"] = detail, now
    checks[url] = prev

for s in SERVICES:
    ok = svc(s)
    prev = svcs.get(s) or {}
    was = prev.get("ok")
    if not ok and was is not False:
        problems.append("🔴 Служба на сервере стоит: %s — проверьте systemctl status %s" % (s, s))
    elif ok and was is False:
        fixes.append("🟢 Служба снова работает: %s" % s)
    prev["ok"], prev["at"] = ok, now
    svcs[s] = prev

if problems or fixes:
    text = "\n".join(problems + fixes)
    if problems:
        text += "\n\nПроверить: ssh на сервер → systemctl status nginx; логи /var/log/nginx/error.log"
    tg(text)

state["updated"] = now
tmp = STATE + ".tmp"
json.dump(state, open(tmp, "w"))
os.replace(tmp, STATE)
print(json.dumps({"problems": len(problems), "fixed": len(fixes), "still_down": len(still)},
                 ensure_ascii=False))
