"""Cloud session wrapper for SignalRunner83.py on the real Exness account.

Adapted from engsamer-pl/supernova-cloud-runner runner/signal_session.py (branch main,
tip 9fd999f), which ran SignalRunner17 on this account for a week. Everything that made
that work is kept: the terminal launched from an INI with the account in it, the retried
login, and the clock that ends the loop cleanly at the deadline instead of killing it.
The list of changes is in APPLY.md.

One session = one GitHub Actions job (GitHub caps a job at 6 hours). The bot's own loop
runs unchanged. This wrapper only:
  * writes tokens.json next to the bot from the job's secrets and deletes it at the end,
  * restores the bot state file from the state dir before the first tick,
  * logs the MT5 terminal in with the account credentials,
  * stops the loop at the deadline and copies the state back to the state dir,
  * refuses to start only for a HARD halt.
Nothing here changes a trading rule.
"""
import datetime
import json
import os
import subprocess
import sys
import time
import threading
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNNER = os.path.join(ROOT, "runner")
STATE_DIR = os.path.join(ROOT, os.environ.get("STATE_DIR", "state-real"))
BOT_FILE = os.environ.get("BOT_FILE", "SignalRunner83.py")
BOT_PATH = os.path.join(RUNNER, BOT_FILE)
BOT_STEM = os.path.splitext(BOT_FILE)[0]
TOKENS = os.path.join(RUNNER, "tokens.json")
STATE_NAME = BOT_STEM + "_state.json"
STATE_MAIN = os.path.join(RUNNER, STATE_NAME)
STATE_SAVED = os.path.join(STATE_DIR, STATE_NAME)
STATE_SAVED_BAK = STATE_SAVED + ".bak"
LOG_FILE = os.path.join(RUNNER, BOT_STEM + "_log.txt")
HEARTBEAT = os.path.join(STATE_DIR, "heartbeat.json")
SUMMARY = os.path.join(ROOT, "session-summary.txt")
NTFY = os.environ.get("NTFY_TOPIC", "").strip()

MAX_MIN = float(os.environ.get("SESSION_MAX_MIN", "345"))
SESSION_ID = os.environ.get("GITHUB_RUN_ID") or str(int(time.time()))

LOGIN = (os.environ.get("MT5_LOGIN") or os.environ.get("EX_REAL_LOGIN") or "").strip()
PASSWORD = os.environ.get("MT5_PASSWORD") or os.environ.get("EX_REAL_PASSWORD") or ""
SERVER = (os.environ.get("MT5_SERVER") or os.environ.get("EX_REAL_SERVER") or "").strip()
MT5_PATH = os.environ.get("MT5_PATH") or ""

READ_ONLY = os.environ.get("READ_ONLY", "true").strip().lower() != "false"
DRY = os.environ.get("SIGNAL_DRY_RUN", "true").strip().lower() != "false"
if READ_ONLY:
    DRY = True

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()

_LAST = {}
_PATHS = {}

# Lines worth reading side by side with the PC bot's log.
SUMMARY_MARKS = (
    "START ", "MODE ", "MT5 CONNECTED", "MT5 INIT", "MT5 RECONNECT", "READINGS",
    "CARD", "SIGNAL", "ORDER", "FILL", "POSITION", "HALT", "STATE ", "ENTRIES",
    "SUPPRESSED", "ERROR", "WARN", "SESSION", "CEILING", "FLOOR",
)


def utc():
    return datetime.datetime.now(datetime.timezone.utc)


def stamp(dt=None):
    return (dt or utc()).strftime("%Y-%m-%dT%H:%M:%SZ")


def say(msg):
    print("[%s] SESSION %s" % (stamp(), msg), flush=True)


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def ntfy(msg):
    if not NTFY:
        return
    try:
        import urllib.request
        req = urllib.request.Request("https://ntfy.sh/" + NTFY, data=msg.encode("utf-8"),
                                     headers={"Title": "SignalRunner cloud session"})
        urllib.request.urlopen(req, timeout=15).read()
        say("NTFY sent")
    except Exception as e:
        say("NTFY failed %s" % e)


def redact(line):
    """The job log of a public repository is public, and the bot's log carries the
    account number and the balance. Keep the shape, drop the figures."""
    import re
    line = re.sub(r"login=\d+", "login=***", line)
    line = re.sub(r"balance=[0-9.]+", "balance=***", line)
    line = re.sub(r"equity=[0-9.]+", "equity=***", line)
    line = re.sub(r"margin_free=[0-9.]+", "margin_free=***", line)
    return line


def write_heartbeat(st=None):
    """Liveness for the repository, no account figures. Written once at the start and
    once at the end, and committed with the state, so a session costs one commit."""
    try:
        st = st or {}
        write_json(HEARTBEAT, {
            "updated_at": utc().isoformat(),
            "bot": BOT_STEM,
            "dry_run": DRY,
            "open_count": int(st.get("open_count") or 0),
            "halted": bool(st.get("halted")),
            "session": SESSION_ID,
        })
    except Exception as e:
        say("HEARTBEAT FAILED %s" % e)


def write_tokens():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN secret is missing")
    write_json(TOKENS, {"bot_token": BOT_TOKEN, "dry_run": DRY})
    say("TOKENS WRITTEN dry_run=%s bot_token=set" % DRY)


def remove_tokens():
    for p in (TOKENS, TOKENS + ".tmp"):
        try:
            if os.path.exists(p):
                os.remove(p)
                say("TOKENS REMOVED")
        except Exception as e:
            say("TOKENS REMOVE FAILED %s" % e)


def _state_files(dirpath):
    out = []
    try:
        for n in os.listdir(dirpath):
            if n.startswith("SignalRunner") and (n.endswith("_state.json") or n.endswith("_state.json.bak")):
                out.append(n)
    except Exception:
        pass
    return sorted(out)


def restore_state():
    os.makedirs(STATE_DIR, exist_ok=True)
    names = _state_files(STATE_DIR)
    if not names:
        say("STATE RESTORE none (no SignalRunner*_state.json in %s yet)" % os.path.basename(STATE_DIR))
        return
    for n in names:
        try:
            with open(os.path.join(STATE_DIR, n), "rb") as s_, open(os.path.join(RUNNER, n), "wb") as d_:
                d_.write(s_.read())
            say("STATE RESTORED %s (%d bytes)" % (n, os.path.getsize(os.path.join(RUNNER, n))))
        except Exception as e:
            say("STATE RESTORE FAILED %s %s" % (n, e))


def save_state_back():
    """Copy the state the bot actually wrote into the state dir. The bot names its files
    after itself, so the wrapper learns the real path from the module where it can."""
    names = []
    if _PATHS.get("state"):
        names.append(os.path.basename(_PATHS["state"]))
    names.extend(_state_files(RUNNER))
    names = [n for n in dict.fromkeys(names) if not n.endswith(".bak")]
    saved = []
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        for n in names:
            src = os.path.join(RUNNER, n)
            if not os.path.exists(src):
                continue
            with open(src, "rb") as s_, open(os.path.join(STATE_DIR, n), "wb") as d_:
                d_.write(s_.read())
            saved.append(n)
            bak = src + ".bak"
            if os.path.exists(bak):
                with open(bak, "rb") as s_, open(os.path.join(STATE_DIR, n + ".bak"), "wb") as d_:
                    d_.write(s_.read())
    except Exception as e:
        say("STATE SAVE BACK FAILED %s" % e)
    if saved:
        say("STATE SAVED BACK %s -> %s" % (", ".join(dict.fromkeys(saved)), os.path.basename(STATE_DIR)))
    else:
        say("STATE MISSING - the bot wrote no state file this session, nothing to commit")


def check_halt():
    st = read_json(STATE_MAIN, {}) or {}
    if not st.get("halted"):
        return False
    reason = st.get("halt_reason")
    if str(st.get("halt_kind") or "soft") != "hard":
        say("SOFT HALT present (%s) - starting anyway, the bot clears its own cool-down" % reason)
        return False
    say("HARD HALT present (%s) - not starting. A human must clear it." % reason)
    ntfy("SignalRunner hard halt: %s. The chain is stopped until a human clears it." % (reason or "unknown"))
    return True


def launch_terminal(path):
    if not path or os.name != "nt":
        return
    tmp = os.environ.get("RUNNER_TEMP") or os.environ.get("TEMP") or "/tmp"
    ini = os.path.join(tmp, "signalrunner_start.ini")
    exe = path if path.lower().endswith("terminal64.exe") else os.path.join(path, "terminal64.exe")
    try:
        with open(ini, "w", encoding="utf-8") as f:
            f.write("[Common]\nLogin=%s\nPassword=%s\nServer=%s\n[Experts]\nEnabled=1\nAllowLiveTrading=1\n"
                    % (LOGIN, PASSWORD, SERVER))
        if READ_ONLY:
            subprocess.Popen([exe], close_fds=True)
            say("TERMINAL LAUNCHED plain (read-only)")
        else:
            subprocess.Popen([exe, "/portable", "/config:" + ini], close_fds=True)
            say("TERMINAL LAUNCHED with trading config")
        time.sleep(20)
    except Exception as e:
        say("TERMINAL LAUNCH FAILED %s" % e)
    finally:
        try:
            os.remove(ini)
        except Exception:
            pass


def login_mt5():
    import MetaTrader5 as mt5
    launch_terminal(MT5_PATH)
    for attempt in range(1, 5):
        try:
            if MT5_PATH:
                ok = mt5.initialize(MT5_PATH, login=int(LOGIN), password=PASSWORD, server=SERVER, timeout=180000)
            else:
                ok = mt5.initialize(login=int(LOGIN), password=PASSWORD, server=SERVER, timeout=180000)
        except Exception as e:
            ok = False
            say("MT5 initialize raised %s" % e)
        say("MT5 initialize attempt %d -> %s (last_error %s)" % (attempt, ok, mt5.last_error()))
        if ok:
            for _ in range(30):
                info = mt5.account_info()
                if info is not None:
                    say(redact("MT5 CONNECTED login=%s server=%s currency=%s balance=%.2f equity=%.2f"
                               % (info.login, info.server, info.currency, info.balance, info.equity)))
                    # His version logged the account and trusted it. This one checks it:
                    # a terminal that came up on a different account is the one mistake
                    # that would trade the wrong money.
                    if str(info.login) != str(LOGIN):
                        raise SystemExit("connected account %s is not the requested %s" % (info.login, LOGIN))
                    ti = mt5.terminal_info()
                    if ti is not None and getattr(ti, "trade_allowed", True) is False:
                        say("WARNING algo trading is off in the terminal - orders will fail 10027")
                    return mt5, info
                time.sleep(2)
        time.sleep(15)
    raise SystemExit("MT5 could not log in after 4 attempts")


class _Clock(object):
    """Stands in for the bot module's time so the deadline ends the loop cleanly."""

    def __init__(self, real, deadline):
        self._real = real
        self._deadline = deadline

    def sleep(self, secs):
        left = self._deadline - self._real.time()
        if left <= 0:
            raise SystemExit(0)
        self._real.sleep(min(secs, left))

    def __getattr__(self, name):
        return getattr(self._real, name)


def run_bot(deadline):
    sys.path.insert(0, RUNNER)
    import importlib
    bot = importlib.import_module(BOT_STEM)
    _PATHS["state"] = getattr(bot, "STATE_FILE", None)
    _PATHS["log"] = getattr(bot, "LOG_FILE", None)
    say("BOT PATHS state=%s log=%s" % (_PATHS["state"], _PATHS["log"]))
    say("BOT MODULE %s version=%s magic=%s poll=%ss base=%s"
        % (bot.BOT_NAME, getattr(bot, "BOT_VERSION", "?"), bot.MAGIC, bot.POLL_SECONDS, bot.BASE_DIR))
    orig_save = bot.save_state

    def _save(st):
        _LAST["st"] = st
        return orig_save(st)

    bot.save_state = _save
    bot.time = _Clock(time, deadline)
    code = 0
    try:
        code = bot.main() or 0
    except SystemExit as e:
        say("BOT STOP deadline or exit (%s)" % e)
    except Exception:
        say("BOT RAISED %s" % traceback.format_exc()[-800:])
        code = 5
    finally:
        if "st" in _LAST:
            try:
                orig_save(_LAST["st"])
                say("STATE FLUSHED on exit")
            except Exception as e:
                say("STATE FLUSH FAILED %s" % e)
    return code


def show_log():
    try:
        path = _PATHS.get("log") or LOG_FILE
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
            say("LOG TAIL %s (%d lines, redacted)" % (path, len(lines)))
            for line in lines[-120:]:
                print(redact(line.rstrip("\n")), flush=True)
        else:
            say("LOG MISSING %s" % path)
    except Exception as e:
        say("LOG READ FAILED %s" % e)


def build_summary():
    """A redacted, filtered copy of the log: the file the dry run is compared against the
    PC bot's log line by line, without the account figures."""
    try:
        path = _PATHS.get("log") or LOG_FILE
        if not os.path.exists(path):
            say("SUMMARY none - no log")
            return
        kept = []
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if any(mark in line for mark in SUMMARY_MARKS):
                    kept.append(redact(line.rstrip("\n")))
        with open(SUMMARY, "w", encoding="utf-8") as f:
            f.write("\n".join(kept) + "\n")
        say("SUMMARY %d lines -> %s" % (len(kept), os.path.basename(SUMMARY)))
    except Exception as e:
        say("SUMMARY FAILED %s" % e)


def main():
    started = utc()
    say("SESSION_START %s max_min=%s dry_run=%s read_only=%s state_dir=%s"
        % (stamp(started), MAX_MIN, DRY, READ_ONLY, os.path.basename(STATE_DIR)))
    say("BOT %s exists=%s" % (BOT_FILE, os.path.exists(BOT_PATH)))
    if not os.path.exists(BOT_PATH):
        ntfy("SignalRunner cloud session: %s missing from the checkout." % BOT_FILE)
        return 4
    try:
        restore_state()
        if check_halt():
            return 3
        write_tokens()
        try:
            mt5, info = login_mt5()
        except SystemExit as e:
            say("SESSION FAILED to connect: %s" % e)
            ntfy("SignalRunner cloud session could not log in to MT5 on %s." % SERVER)
            return 2
        write_heartbeat()
        deadline = time.time() + MAX_MIN * 60
        code = run_bot(deadline)
        say("BOT EXIT code=%s" % code)
        if code in (5, 6):
            ntfy("SignalRunner halted itself (exit %s). The chain is stopped until it is cleared." % code)
        return code
    finally:
        save_state_back()
        write_heartbeat(_LAST.get("st"))
        build_summary()
        remove_tokens()
        show_log()
        say("SESSION_END %s" % stamp())


if __name__ == "__main__":
    sys.exit(main())
