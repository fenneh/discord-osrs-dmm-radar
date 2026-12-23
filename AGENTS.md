# AGENTS.md

Guide for coding agents working in the `discord-osrs-dmm-radar` repository.

## Dev commands

This repo uses Python 3.12+ standard library only (no `pyproject.toml`, no external packages, and no lint/test CI workflow). Unit tests use stdlib `unittest`.

```bash
python3 -m py_compile dmm.py                                          # syntax check
python3 -m unittest discover -v                                       # run unit tests
python3 dmm.py dump                                                   # live fetch; prints first 3 parsed pins
DISCORD_WEBHOOK_URL=... python3 dmm.py preview 3                      # posts 3 recent verified pins to webhook
DISCORD_WEBHOOK_URL=... STATE_FILE=./data/seen.json python3 dmm.py loop  # run poller locally
docker build -t dmm-radar .                                           # build container image
```

`dump` and `preview` hit the live `https://dmmradar.com/map/__data.json` endpoint. `preview` and `loop` send real HTTP POSTs to `DISCORD_WEBHOOK_URL` (and `EVENTS_WEBHOOK_URL`), so point them at a test webhook when verifying changes.

## Repository layout

```text
dmm.py                       # Poller, SvelteKit devalue expander, Discord embeds, event scheduler, CLI
test_dmm.py                  # Stdlib unittest coverage for parser, state persistence, webhook retries, and poller
Dockerfile                   # python:3.12-slim image running `python dmm.py loop` with `/app/data`
Procfile                     # Worker process entrypoint (`worker: python dmm.py loop`)
.env.example                 # Core env vars (omits optional EVENTS_WEBHOOK_URL, WATCH_TTL_HOURS, EVENT_LEAD_MINUTES)
.github/workflows/deploy.yml # Push-to-main deploy workflow
```

## Key invariants and gotchas

1. **Zero external dependencies (`dmm.py`, `Dockerfile`)**:
   - `dmm.py` must stay Python 3.12+ stdlib-only unless `Dockerfile` is updated to install dependencies. `Dockerfile` only copies `dmm.py` and runs no package manager.
2. **SvelteKit devalue payload parsing (`expand()`, `get_state()`)**:
   - `dmmradar.com/map/__data.json` uses SvelteKit's devalue index-reference format where negative integers represent `None`/absent values and references may cycle (`seen` set guards recursion).
   - `get_state()` finds the first node whose `data[0]` dict contains `"deathPins"`. Upstream route or schema changes will raise `StopIteration` or `KeyError`, which `cmd_loop()` catches and logs as `poll error`.
3. **Shared state file and persistence (`load_state()`, `save_state()`)**:
   - Death pin IDs and scheduled event IDs share a single JSON object at `STATE_FILE` (default `/app/data/seen.json`).
   - `load_state()` maintains backwards compatibility with legacy list-format state files by converting lists into `{pid: {"status": "done"}}`.
   - `save_state()` truncates to the most recent 5,000 entries by dict insertion order. Save immediately after each posted pin, late clip, or event transition so a mid-poll crash does not cause duplicate posts.
4. **First-run backlog seeding (`cmd_loop()`)**:
   - When `load_state()` returns empty (missing file, unreadable JSON, or `{}`), `cmd_loop()` seeds all currently verified pins as `"done"` before polling so fresh deploys do not spam old deaths.
   - Seeding only records pins; past scheduled events older than `EVENT_GRACE` (1 hour) are marked `"missed"` during the first `process_events()` pass.
5. **Clipless pin watch lifecycle (`run_once()`, `is_expired()`)**:
   - Only pins with `status == "verified"` are posted (`is_postable()`).
   - If a verified pin has no clips when posted, its state is saved as `{"status": "watching", "created_at": ...}`. Subsequent polls post clips once they appear and flip status to `"done"`. Entries older than `WATCH_TTL` (`WATCH_TTL_HOURS`, default `12`) expire to `"done"`.
6. **Discord embeds, clips, and rate pacing (`post_pin()`, `post_clips()`, `run_once()`)**:
   - Clip URLs are posted as separate `{"content": url}` messages after the embed so Discord renders inline video players. `pick_clip_urls()` returns only `twitch.tv` URLs if any exist, otherwise all clip URLs.
   - Keep the sleeps (`0.4s` between clips, `0.8s` between pins) to stay clear of Discord webhook rate limits.
7. **Hardcoded schedule and timezone copy (`DAYS`, `SCHEDULE`, `build_event_embed()`)**:
   - `DAYS` is hardcoded for Season 3 (June 6-15, 2026, with June 11 intentionally omitted).
   - `SCHEDULE` fires on UTC timestamps (`09:00` blood money, `15:00`/`23:00` missions, `19:00` breach) while embed text hardcodes BST labels (`16:00`/`00:00`/`20:00 BST`).
   - `build_event_embed()` derives breach and mission countdown titles from `EVENT_LEAD` (`EVENT_LEAD_MINUTES`).
8. **Import-time env evaluation**:
   - All environment variables (`STATE_FILE`, `POLL_INTERVAL`, `WEBHOOK_URL`, `EVENTS_WEBHOOK_URL`, `WATCH_TTL`, `EVENT_LEAD`) are read at module import time. Any test or script importing `dmm` must set env vars beforehand or patch the module globals directly.
9. **Liveness heartbeat (`run_once()`)**:
   - Keep the per-poll stdout heartbeat (`poll: pins=... verified=... new=... watching=... state=...`) with `flush=True` (paired with `PYTHONUNBUFFERED=1` in `Dockerfile`).

## Style and conventions

- Python 3.12+, `from __future__ import annotations`, stdlib only (`urllib.request`, `json`, `datetime`, `pathlib`).
- Keep the implementation single-file in `dmm.py` unless complexity justifies splitting into a package.
- Check `dmm.py` with `python3 -m py_compile dmm.py` before committing; note that pushes to `main` trigger `.github/workflows/deploy.yml`.
