#!/usr/bin/env python3
# Счётчик просмотров портфолио tfportfolio.mooo.com
# Разбирает /var/log/nginx/tfportfolio.log и пишет JSON:
#   /root/limits-monitor/portfolio_visits.json
import json
import re
import os
from datetime import datetime, date

LOG = "/var/log/nginx/tfportfolio.log"
OUT = "/root/limits-monitor/portfolio_visits.json"

# строки вида: 1.2.3.4 - - [15/Nov/2026:00:01:29 +0300] "GET / HTTP/1.1" 200 ...
LINE = re.compile(r'^(\S+) \S+ \S+ \[([^\]]+)\] "(\S+) (\S+)')
MONTHS = {m: i + 1 for i, m in enumerate(
    ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"])}

today = date.today()
views_today = 0
views_total = 0
ips_today = set()
ips_all = set()
days = {}  # 'YYYY-MM-DD' -> views

if os.path.exists(LOG):
    with open(LOG, encoding="utf-8", errors="ignore") as f:
        for line in f:
            m = LINE.match(line)
            if not m:
                continue
            ip, tstr, method, path = m.group(1), m.group(2), m.group(3), m.group(4)
            if method not in ("GET", "HEAD"):
                continue
            # не считаем служебные и роботов по картинкам: только страницы
            if not (path == "/" or path.startswith("/index") or
                    path.startswith("/resume") or path.startswith("/diantus-case")
                    or path.startswith("/house-plan")):
                continue
            if "bot" in line.lower() or "spider" in line.lower() or "curl" in line.lower():
                continue
            mo = re.match(r"\d+/(\w+)/(\d+)", tstr)
            if not mo:
                continue
            d = date(int(mo.group(2)), MONTHS.get(mo.group(1), 1), int(tstr.split("/")[0]))
            key = d.isoformat()
            days[key] = days.get(key, 0) + 1
            views_total += 1
            ips_all.add(ip)
            if d == today:
                views_today += 1
                ips_today.add(ip)

data = {
    "updated": datetime.now().isoformat(timespec="seconds"),
    "views_today": views_today,
    "unique_today": len(ips_today),
    "views_total": views_total,
    "unique_total": len(ips_all),
    "by_day": dict(sorted(days.items())[-30:]),
}
os.makedirs(os.path.dirname(OUT), exist_ok=True)
with open(OUT, "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=1)
print(json.dumps(data, ensure_ascii=False))
