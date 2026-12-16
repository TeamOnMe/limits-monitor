#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Сторож api.hip.hosting: пишет в Telegram, когда панель провайдера оживёт.

Сейчас (16.12.2026) api.hip.hosting отдаёт Cloudflare 1033 (HTTP 530) —
туннель провайдера лежит, из-за этого не войти в my.hip.hosting и не оплатить
тариф. Как только API начнёт отвечать (не 530), придёт сообщение один раз.
Пока лежит — тишина, чтобы не спамить.
"""
import json, os, time, urllib.error, urllib.request

STATE = "/root/limits-monitor/hip_watch.json"
ENV = "/root/.hermes/.env"
URL = "https://api.hip.hosting/"


def env(name):
    try:
        for line in open(ENV, encoding="utf-8"):
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return ""


def tg(text):
    token, chat = env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_HOME_CHANNEL")
    if not token or not chat:
        return False
    req = urllib.request.Request(
        "https://api.telegram.org/bot%s/sendMessage" % token,
        data=json.dumps({"chat_id": chat, "text": text}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read() or b"{}").get("ok", False)
    except Exception:
        return False


def check():
    try:
        req = urllib.request.Request(URL, headers={"User-Agent": "hip-watch/1.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0


try:
    st = json.load(open(STATE))
except Exception:
    st: dict = {"down": None, "alerted": False}

code = check()
now = int(time.time())
alive = 200 <= code < 500 and code != 430

if alive and not st.get("alerted"):
    ok = tg("🟢 Панель HIP Hosting снова отвечает (api.hip.hosting → %s).\n"
            "Можно зайти в my.hip.hosting и продлить сервер — оплата просрочена с 12.12." % code)
    st["alerted"] = True
    st["alerted_at"] = now
    st["sent"] = bool(ok)
elif alive:
    pass
elif code in (530, 0):
    pass                       # лежит — молчим
else:
    pass

st["last_code"] = code
st["last_check"] = now
tmp = STATE + ".tmp"
json.dump(st, open(tmp, "w"))
os.replace(tmp, STATE)
print(json.dumps({"code": code, "alerted": st.get("alerted")}))
