#!/usr/bin/env python3
# Стор оповещений о лимитах/здоровье -> Telegram.
# Условия (пороги в alerts.cfg.json):
#  - суточный расход подписки превысил daily_tokens_limit
#  - данные дашборда не обновлялись дольше stale_minutes (cron/мост упал)
#  - порт моста 127.0.0.1:4100 не слушается
#  - бесплатные модели перешли в лимит (или вышли из него)
# Анти-спам: состояние в alert_state.json, повторные алерты не чаще cooldown_hours.
# Запуск: python3 opencode_alert.py [--test]
import json, os, socket, sys, time, urllib.request

BASE = "/root/limits-monitor"
CFG = BASE + "/alerts.cfg.json"
STATE = BASE + "/alert_state.json"
HERMES_ENV = "/root/.hermes/.env"

def env(name):
    for line in open(HERMES_ENV, encoding="utf-8"):
        if line.startswith(name + "="):
            return line.split("=", 1)[1].strip()
    return ""

cfg = {"daily_tokens_limit": 500000, "stale_minutes": 25, "cooldown_hours": 6}
if os.path.exists(CFG):
    try:
        cfg.update(json.load(open(CFG)))
    except Exception:
        pass

def load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {}

def save_state(s):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f)
    os.replace(tmp, STATE)

def tg_send(text):
    token = env("TELEGRAM_BOT_TOKEN")
    chat = cfg.get("chat_id") or env("TELEGRAM_HOME_CHANNEL")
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

def jload(p):
    try:
        return json.load(open(p))
    except Exception:
        return {}

now = time.time() * 1000
state = load_state()
alerts = []
oc = jload("/var/www/site/limits/opencode_go.json")

# --- 1) расход подписки ---
# 1а. Официальные окна подписки: GET /zen/go/v1/usage (rolling 5 ч, неделя, месяц).
#     Это единственный источник, который знает настоящий лимит, — алертим по нему.
sub_warn = cfg.get("subscription_warn") or {"rolling": 70, "weekly": 85, "monthly": 85}
if not isinstance(sub_warn, dict):
    sub_warn = {"rolling": 70, "weekly": 85, "monthly": 85}
oclim = jload("/var/www/site/limits/oc_limits.json")
wins = oclim.get("windows") or {}
WNAMES = (("rolling", "5-часовое окно"), ("weekly", "недельное окно"), ("monthly", "месячное окно"))
over = []
for name, label in WNAMES:
    w = wins.get(name) or {}
    pct = w.get("percent")
    if pct is not None and pct >= float(sub_warn.get(name, 100)):
        over.append((name, label, pct, w.get("resetsAt")))
if over:
    lines = ["🟠 Подписка OpenCode Go расходуется: %s — %s%%" % (label, pct) for _, label, pct, _ in over]
    alert = {
        "key": "sub_" + over[0][0],
        "text": "\n".join(lines) + "\nСброс окна: " + (over[0][3] or "—") +
                "\nЕсли так идёт — переключите тяжёлые задачи на бесплатные модели "
                "(/model или oc --model ...-free).",
        "repeat": True,
    }
    alerts.append(alert)

# 1б. Аномалия учёта: токенов за сутки сильно больше обычного.
#     Порог в alerts.cfg.json; цифра приблизительная (токены сессий раскладываются
#     по дням), поэтому она годится только для «стоп, что-то не так», а не для лимита.
tok_today = ((oc.get("total_today") or {}).get("total")) or 0
avg_day = ((oc.get("forecast") or {}).get("avg_tokens_day")) or 0
if tok_today > cfg["daily_tokens_limit"]:
    alerts.append({
        "key": "daily_over",
        "text": ("🟠 Необычно много токенов через подписку Go: %s сегодня (порог %s, обычный день ~%s).\n"
                 "Похоже на зациклившуюся задачу или кроне. Лимиты подписки при этом: %s.") %
                (format(tok_today, ",").replace(",", " "),
                 format(cfg["daily_tokens_limit"], ",").replace(",", " "),
                 format(avg_day, ",").replace(",", " ") or "—",
                 ", ".join("%s %s%%" % (label.replace(" окно", ""), (wins.get(n) or {}).get("percent", "?"))
                           for n, label in WNAMES)),
        "repeat": True,
    })


# --- 2) сборщики не обновлялись ---
upd = oc.get("updated") or 0
if now - upd > cfg["stale_minutes"] * 60000:
    alerts.append({
        "key": "stale_data",
        "text": ("🔴 Дашборд лимитов не обновлялся %d минут (cron или мост?).\n"
                 "Проверьте: systemctl status opencode-bridge, crontab -l.") %
                int((now - upd) / 60000),
        "repeat": False,
    })

# --- 3) мост удалён 14.11.2026 (не нужен: Hermes ходит напрямую в OpenCode Go) ---
# Проверка порта 4100 отключена, чтобы не слать ложные алерты.

# --- 4) переход лимита бесплатных ---
st = jload("/var/www/site/limits/status.json")
lim_active = bool(st.get("limit_active"))
prev_lim = state.get("limit_active")
if prev_lim is not None and lim_active != prev_lim:
    alerts.append({
        "key": "free_limit_switch",
        "text": ("⚪ Бесплатные модели OpenCode: %s") %
                ("лимит исчерпан — бот перешёл на подписку Go" if lim_active
                 else "лимит сбросился — снова доступны бесплатно"),
        "repeat": False,
    })
state["limit_active"] = lim_active

# --- отправка с анти-спамом ---
cooldown = cfg["cooldown_hours"] * 3600 * 1000
sent = 0
for a in alerts:
    key = a["key"]
    last = state.get("sent", {}).get(key, 0)
    if a.get("repeat") and now - last < cooldown:
        continue
    if not a.get("repeat") and now - last < 60000:
        continue
    if tg_send(a["text"]):
        state.setdefault("sent", {})[key] = int(now)
        sent += 1

if os.environ.get("OC_ALERT_TEST") or "--test" in sys.argv:
    tg_send("✅ Стор лимитов подключён: буду писать сюда о расходе подписки, сбоях моста и лимитах бесплатных моделей.")

# --- утренний дайджест (--digest, крон 09:00 МСК) ---
if "--digest" in sys.argv:
    from datetime import datetime, timedelta, timezone
    TZ = timezone(timedelta(hours=3))
    import sqlite3
    now_local = datetime.now(TZ)
    y0 = datetime(now_local.year, now_local.month, now_local.day, tzinfo=TZ) - timedelta(days=1)
    y_start = int(y0.timestamp() * 1000)
    y_end = y_start + 86400000
    reqs = toks = errs = 0
    # основной источник — state.db (там реальные вызовы, включая provider="custom")
    try:
        for line in open(BASE + "/ocgo_usage.jsonl", encoding="utf-8"):
            try:
                r = json.loads(line)
            except Exception:
                continue
            if y_start <= (r.get("ts") or 0) < y_end:
                if r.get("err"):
                    errs += 1
                else:
                    reqs += r.get("reqs") or 0
                    toks += r.get("total") or 0
    except FileNotFoundError:
        pass
    if reqs == 0 and toks == 0:
        try:
            con = sqlite3.connect("file:/root/.hermes/state.db?mode=ro", uri=True)
            row = con.execute("""
              select coalesce(sum(api_call_count),0), coalesce(sum(input_tokens+output_tokens),0)
              from session_model_usage
              where (billing_provider = 'opencode-go'
                     or billing_base_url like '%opencode.ai/zen/go%')
                and last_seen >= ? and last_seen < ?
            """, (y_start / 1000, y_end / 1000)).fetchone()
            con.close()
            reqs, toks = int(row[0] or 0), int(row[1] or 0)
        except Exception:
            pass
    free_used = st.get("used_24h", 0)
    free_lim = st.get("limit", 200)
    stt = jload("/var/www/site/limits/status.json")
    lim_now = "лимит исчерпан" if stt.get("limit_active") else "в норме"
    y_date = datetime.fromtimestamp(y_start / 1000, TZ).strftime("%d.%m")
    text = (f"🌅 Дайджест за {y_date}:\n"
            f"• Подписка Go: {reqs} запросов, {toks} токенов, {errs} ошибок\n"
            f"• Бесплатные: {free_used}/{free_lim} за 24 ч ({lim_now})\n"
            f"• Мост и сборщики: {'работают' if (not alerts or all(a['key'] != 'stale_data' for a in alerts)) else 'есть проблемы — см. алерты выше'}")
    today_str = datetime.now(TZ).strftime("%Y-%m-%d")
    if state.get("digest_sent") != today_str:
        if tg_send(text):
            state["digest_sent"] = today_str

save_state(state)
print("alerts=%d sent=%d tok_today=%d" % (len(alerts), sent, tok_today))
