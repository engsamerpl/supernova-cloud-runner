"""One-shot M5 export from the broker terminal. Read-only: it copies bars and exits.

Nothing here touches the bot: no state, no tokens, no orders, no trading rule. It logs the
terminal in with the same secrets the session uses, copies M5 bars for the symbols it is given
over a date range, writes one JSON per symbol, and prints a summary line per symbol.

Env:
  MT5_LOGIN / MT5_PASSWORD / MT5_SERVER   the account (same names as the session)
  MT5_PATH                                terminal64.exe
  M5_SYMBOLS   comma-separated broker symbols (EURUSDc, BTCUSDc, ...)
  M5_FROM      "2026.11.05 00:00"   M5_TO "2026.12.31 23:59"   (server time)
  M5_OUT       output directory (default: export)
"""
import datetime
import json
import os
import sys
import time

import MetaTrader5 as mt5

LOGIN = (os.environ.get("MT5_LOGIN") or os.environ.get("EX_REAL_LOGIN") or "").strip()
PASSWORD = os.environ.get("MT5_PASSWORD") or os.environ.get("EX_REAL_PASSWORD") or ""
SERVER = (os.environ.get("MT5_SERVER") or os.environ.get("EX_REAL_SERVER") or "").strip()
PATH = os.environ.get("MT5_PATH") or ""
SYMBOLS = [s.strip() for s in (os.environ.get("M5_SYMBOLS") or "").split(",") if s.strip()]
FROM = os.environ.get("M5_FROM", "2026.11.05 00:00")
TO = os.environ.get("M5_TO", "2026.12.31 23:59")
OUT = os.environ.get("M5_OUT", "export")
TF_NAME = (os.environ.get("M5_TIMEFRAME") or "M5").strip().upper()


def say(msg):
    print(msg, flush=True)


def parse_dt(s):
    return datetime.datetime.strptime(s, "%Y.%m.%d %H:%M")


def login():
    for attempt in range(1, 5):
        try:
            if PATH and os.path.exists(PATH):
                ok = mt5.initialize(PATH, login=int(LOGIN), password=PASSWORD,
                                    server=SERVER, timeout=180000)
            else:
                ok = mt5.initialize(login=int(LOGIN), password=PASSWORD, server=SERVER,
                                    timeout=180000)
        except Exception as e:
            say("MT5 initialize raised %s" % e)
            ok = False
        say("MT5 initialize attempt %d -> %s (last_error %s)" % (attempt, ok, mt5.last_error()))
        if ok:
            info = mt5.account_info()
            if info is not None:
                say("MT5 CONNECTED login=%s server=%s currency=%s" % (info.login, info.server,
                                                                     info.currency))
                if str(info.login) != str(LOGIN):
                    raise SystemExit("connected account %s is not the requested one" % info.login)
                return True
        time.sleep(20)
    return False


def main():
    if not SYMBOLS:
        raise SystemExit("M5_SYMBOLS is empty")
    tf = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 16385}.get(TF_NAME)
    if tf is None:
        raise SystemExit("M5_TIMEFRAME %s is not supported" % TF_NAME)
    d_from, d_to = parse_dt(FROM), parse_dt(TO)
    os.makedirs(OUT, exist_ok=True)
    if not login():
        raise SystemExit("could not log the terminal in")
    total = 0
    rows = []
    for sym in SYMBOLS:
        try:
            if not mt5.symbol_select(sym, True):
                say("M5 %s SKIP symbol_select failed (%s)" % (sym, mt5.last_error()))
                rows.append({"symbol": sym, "count": 0, "error": "symbol_select"})
                continue
            bars = mt5.copy_rates_range(sym, tf, d_from, d_to)
            if bars is None:
                say("M5 %s SKIP copy_rates_range None (%s)" % (sym, mt5.last_error()))
                rows.append({"symbol": sym, "count": 0, "error": str(mt5.last_error())})
                continue
            data = [[int(b["time"]), float(b["open"]), float(b["high"]), float(b["low"]),
                     float(b["close"])] for b in bars]
            rec = {"symbol": sym, "tf": TF_NAME, "count": len(data), "from": FROM, "to": TO, "bars": data}
            with open(os.path.join(OUT, "%s.json" % sym), "w", encoding="utf-8") as f:
                json.dump(rec, f, separators=(",", ":"))
            first = datetime.datetime.utcfromtimestamp(data[0][0]).strftime("%Y-%m-%d %H:%M") if data else "-"
            last = datetime.datetime.utcfromtimestamp(data[-1][0]).strftime("%Y-%m-%d %H:%M") if data else "-"
            say("%s %s count=%d first=%s last=%s" % (TF_NAME, sym, len(data), first, last))
            rows.append({"symbol": sym, "count": len(data), "first": first, "last": last})
            total += len(data)
        except Exception as e:
            say("M5 %s ERROR %s" % (sym, e))
            rows.append({"symbol": sym, "count": 0, "error": str(e)})
    # Delivery: the artifact needs a token to download, so every symbol also goes to the user's
    # own ntfy topic as its own small gzipped file (the free tier refuses anything near 4 MB, and
    # one symbol is about 100 KB). No repo is touched either way.
    topic = (os.environ.get("NTFY_TOPIC") or "").strip()
    if topic:
        import gzip
        import urllib.request
        posted = 0
        for r in rows:
            path = os.path.join(OUT, "%s.json" % r["symbol"])
            if not os.path.exists(path):
                continue
            try:
                with open(path, encoding="utf-8") as f:
                    blob = f.read().encode("utf-8")
                gz = gzip.compress(blob, 9)
                for attempt in (1, 2):
                    try:
                        req = urllib.request.Request(
                            "https://ntfy.sh/%s" % topic, data=gz, method="PUT",
                            headers={"Filename": "%s_%s.json.gz" % (r["symbol"], TF_NAME),
                                     "Title": "%s %s" % (TF_NAME.lower(), r["symbol"]),
                                     "Content-Type": "application/gzip"})
                        urllib.request.urlopen(req, timeout=60)
                        posted += 1
                        break
                    except Exception as e:
                        say("M5 POST %s attempt %d failed %s" % (r["symbol"], attempt, e))
                        time.sleep(2)
                time.sleep(0.4)
            except Exception as e:
                say("M5 POST %s FAILED %s" % (r["symbol"], e))
        say("M5 POSTED ntfy files=%d of %d" % (posted, len(rows)))
    with open(os.path.join(OUT, "_summary.json"), "w", encoding="utf-8") as f:
        json.dump({"from": FROM, "to": TO, "symbols": rows, "total_bars": total}, f, indent=1)
    say("%s EXPORT DONE symbols=%d bars=%d" % (TF_NAME, len(SYMBOLS), total))
    try:
        mt5.shutdown()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
