"""One-shot, read-only dump of the signal archive from the bus.

Logs in with the bot token the session already uses, reads /signals (growing the limit until
the answer comes back shorter), and posts the records to the user's ntfy topic in small chunks.
No writes to the bus, no orders, no state, no bot code touched.
"""
import http.cookiejar
import json
import os
import sys
import time
import urllib.parse
import urllib.request

BASE = os.environ.get("BUS_BASE", "https://trading-bus.rafiqly.workers.dev").rstrip("/")
TOKEN = (os.environ.get("BOT_TOKEN") or "").strip()
TOPIC = (os.environ.get("NTFY_TOPIC") or "").strip()
CHUNK = int(os.environ.get("SIGNALS_CHUNK", "25"))


def say(m):
    print(m, flush=True)


def main():
    if not TOKEN:
        raise SystemExit("BOT_TOKEN is empty")
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    body = urllib.parse.urlencode({"token": TOKEN}).encode()
    UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/120.0 Safari/537.36")
    hdrs = {"User-Agent": UA, "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/x-www-form-urlencoded"}
    try:
        r = op.open(urllib.request.Request(BASE + "/login", data=body, method="POST",
                                          headers=hdrs), timeout=30)
        say("BUS LOGIN http=%s" % r.status)
    except urllib.error.HTTPError as e:
        say("BUS LOGIN FAILED http=%s body=%s" % (e.code, (e.read() or b"")[:300]))
        return 2
    recs, limit = [], 50
    while limit <= 2000:
        u = "%s/signals?limit=%d" % (BASE, limit)
        try:
            with op.open(urllib.request.Request(u, headers=hdrs), timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            say("BUS READ limit=%d FAILED %s" % (limit, e))
            break
        items = data if isinstance(data, list) else (data.get("signals") or data.get("records") or [])
        say("BUS READ limit=%d got=%d" % (limit, len(items)))
        recs = items
        if len(items) < limit:
            break
        limit *= 2
    say("BUS TOTAL records=%d" % len(recs))
    if recs:
        ids = [str(x.get("signal_id") or x.get("id") or "") for x in recs]
        say("BUS IDS first=%s last=%s" % (ids[0], ids[-1]))
    if not TOPIC:
        say("BUS no NTFY_TOPIC - nothing posted")
        return 0
    posted = 0
    for i in range(0, len(recs), CHUNK):
        part = recs[i:i + CHUNK]
        blob = json.dumps({"part": i // CHUNK, "records": part}, ensure_ascii=False).encode("utf-8")
        for attempt in (1, 2):
            try:
                req = urllib.request.Request(
                    "https://ntfy.sh/%s" % TOPIC, data=blob, method="PUT",
                    headers={"Filename": "signals-%03d.json" % (i // CHUNK),
                             "Title": "signals %d" % (i // CHUNK),
                             "Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=60)
                posted += 1
                break
            except Exception as e:
                say("BUS POST part %d attempt %d failed %s" % (i // CHUNK, attempt, e))
                time.sleep(2)
        time.sleep(0.3)
    say("BUS POSTED parts=%d" % posted)
    return 0


if __name__ == "__main__":
    sys.exit(main())
