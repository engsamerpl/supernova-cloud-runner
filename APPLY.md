# The bot on GitHub Actions

This folder is his proven setup, adapted to run `SignalRunner83.py` (v98) instead of
`SignalRunner17.py`. Source: `engsamer-pl/supernova-cloud-runner`, branch `main`, tip
`9fd999f`. The two files are `.github/workflows/session.yml` and `runner/signal_session.py`,
both taken from his versions with the changes listed at the bottom.

Nothing here changes a trading rule.

## Layout

```
.github/workflows/session.yml     one session per job, 345 minutes, the job queues the next
runner/signal_session.py          the wrapper: tokens, state, MT5 login, deadline, summary
state-real/ENTRIES_ENABLED        the bot's own entry gate: delete this file to pause entries
state-real/heartbeat.json         liveness only, written by the wrapper, no account figures
.gitignore                        keeps the bot file, tokens, logs and account data out
```

The bot file itself is **not** in this repo. The workflow clones the private repo with a
deploy key, copies `SignalRunner83.py` into `runner/`, and deletes it at the end of the
job. That is his design and it is the reason a public repo can be used at all.

`STATE_DIR` is `state-real`, and the bot resolves it as the sibling of its own directory,
so the layout above has to stay exactly as it is: bot in `runner/`, state in `state-real/`.

## Repository secrets

He types each one into Settings, Secrets and variables, Actions. None of them passes
through anyone else.

| Secret | What goes in it |
| --- | --- |
| `EX_REAL_LOGIN` | the account number |
| `EX_REAL_PASSWORD` | the account password |
| `EX_REAL_SERVER` | the server name exactly as the terminal shows it, e.g. `Exness-MT5Real34` |
| `BOT_TOKEN` | the `bot_token` from his current `tokens.json` |
| `NTFY_TOPIC` | `samer2312` |
| `BOT_KEY_B64` | base64 of an SSH **private** deploy key that can read the private bot repo. Generate a fresh key pair, put the public half on the private repo as a deploy key (read-only), and paste the private half base64-encoded here: `base64 -w0 deploy_key` |
| `STATE_KEY_B64` | the key the state file is sealed with. **His workflow set this to the same value as `BOT_KEY_B64`.** If the old state is reused, this has to stay that same value or the bot cannot open it |

## Repository variables (Variables tab, not secrets)

| Variable | When unset |
| --- | --- |
| `SIGNAL_DRY_RUN` | unset means dry run. Only the exact string `false` sends real orders. |
| `BOT_FILE` | `SignalRunner83.py` |
| `BOT_REPO` | `engsamer-pl/supernova-bot` |

## What the state needs before the first session

`state-real/SignalRunner17_state.json` is the bot's sealed state from the old repo, about
90 KB, and it is the one file the export could not carry. v98 migrates it automatically:
`STATE_LEGACY` in the bot looks for exactly that name next to itself, and `restore_state()`
copies it from `state-real/` into `runner/` before the first tick.

Without it the session starts from a default state. The bot then raises its own
`STATE LOST` halt alert, blocks new entries and keeps managing what is open. That is safe,
but it forgets which cards it has already consumed, so the first thing to do is fetch that
file while the old account is still signed in.

It has to be committed with the same `STATE_KEY_B64` it was sealed with, or it is
unreadable and the bot behaves as if there were no state at all.

## Dry run, before any money moves

1. Push the four files. Leave `SIGNAL_DRY_RUN` unset.
2. Actions, session, Run workflow.
3. Read the job log in this order: `STATE RESTORED`, `TOKENS WRITTEN dry_run=True`,
   `TERMINAL LAUNCHED with trading config`, `MT5 initialize attempt 1 -> True`,
   `MT5 CONNECTED login=*** ...`, then the bot's own `MODE DRY RUN` banner.
4. Download the `session-summary-<run id>` artifact. It is the log filtered to the lines
   that matter (START, MODE, MT5 CONNECTED, READINGS, CARD, ORDER, POSITION, HALT, STATE,
   ENTRIES, SUPPRESSED, ERROR, WARN) with the account number and the balance masked.
5. Diff it against the same filtered lines from the PC bot's log for the same hours. The
   `READINGS` lines and the card decisions should agree card for card.
6. Leave it a day, then set `SIGNAL_DRY_RUN=false`.

The masking is not decoration. In a public repository the job log and the artifacts are
readable by anyone, and the bot's log carries the account number and the balance. His
version printed them in clear. This one does not.

## Stopping it

Three levels, all his own mechanisms except the last:

- **Pause new entries, keep managing what is open**: delete `state-real/ENTRIES_ENABLED`.
  The bot is fail-closed: no file, no new position. This is v41 and it is already in v98.
- **Stop the chain**: Actions, session, cancel the queued run. The running session finishes
  its 345 minutes, the queue is empty, and the cron watchdog will restart it unless the
  workflow is disabled too.
- **Stop it properly**: disable the workflow in the Actions tab. Nothing restarts it until
  it is enabled again.

## Cutover

Two bots on one account trade the same card twice. Stop the PC bot before setting
`SIGNAL_DRY_RUN=false`.

## Where it breaks, and what it looks like

| Symptom | Cause |
| --- | --- |
| `BOT_KEY_B64 secret is missing`, or the clone fails | deploy key missing, or the public half is not on the private repo |
| `SignalRunner83.py not found in engsamer-pl/supernova-bot` | v98 has to be in the private repo; only up to SignalRunner17 is there today |
| `MT5 could not log in after 4 attempts` | server name, or the installer. The terminal is launched from an INI with Login/Password/Server, so the credentials reach the terminal either way |
| `connected account N is not the requested M` | the terminal came up on a different account. The session stops instead of trading the wrong money |
| `STATE RESTORE none` | the state file is not in `state-real/`. Safe, but the bot starts fresh and says so |
| `HARD HALT present` | the bot halted itself and needs a person. The chain stops and an ntfy alert goes out |
| a scheduled run arriving late | normal. Not a fault. |

## Where this differs from his version

| | his | this | why |
| --- | --- | --- | --- |
| session length | 345 minutes, `SESSION_MAX_MIN` | same | his number, unchanged |
| stop at the deadline | his `_Clock` replaces the bot's `time`, so `sleep` raises `SystemExit` at the deadline | same, kept verbatim | it ends the loop cleanly without editing the bot, and flushes the state on the way out. Better than my first patch, which rewrote `MAX_POLLS` in his file |
| MT5 login | INI with Login/Password/Server plus `AllowLiveTrading=1`, terminal started `/portable /config:`, then `mt5.initialize(login=...)` with four attempts | same, kept verbatim | proven on a runner. My first patch used a Python login only |
| account check | logs the account and trusts it | stops if the connected account is not the requested one | a terminal on the wrong account is the one mistake that trades the wrong money |
| installer host | `download.terminal.free` | `download.mql5.com`, same path | same CDN, same 5,897,168-byte file, but the vendor's own host |
| commits | a thread commits `state-real/heartbeat.json` every 5 minutes, so about 70 commits per session and roughly 280 a day | heartbeat written at the start and the end, committed with the state: **one commit per session** | that commit volume is the most likely reason an automated-trading repo reads as bulk activity |
| logs | printed in the job log, account number and balance in clear | printed redacted, plus a redacted summary artifact | a public repo's job log is public |
| watchdog | cron `*/30` | cron `*/10` | same job, recovers three times faster; a run that finds a session already going is held by the concurrency group |
| handoff | final `if: always()` step dispatches the next session | same, kept verbatim | it runs even when the bot step fails, which is strictly safer than my timed dispatch |
| reader secrets | `EXNESS_WEB_*`, `GMAIL_APP_PASSWORD`, reader cookies | dropped | v98 is feed-only: the cards arrive on the keyed feed, the reader runs outside GitHub |
| entry gate | `state-real/ENTRIES_ENABLED` | same | it is the bot's own fail-closed gate and it is already in v98. My `BOT_ENABLED` variable was unnecessary |

## What is still missing before a dry run on a clean account

1. A repo on the new account with these four files.
2. `SignalRunner83.py` in the private bot repo, which today holds only up to
   `SignalRunner17.py`.
3. A deploy key on that private repo, and its base64 in `BOT_KEY_B64`.
4. `state-real/SignalRunner17_state.json`, fetched from the old repo while it is signed in,
   plus the `STATE_KEY_B64` it was sealed with.
5. The six secrets typed in.
