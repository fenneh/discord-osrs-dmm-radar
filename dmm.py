"""dmm-radar poller: fetch verified death pins from dmmradar.com and post to Discord."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA_URL = "https://dmmradar.com/map/__data.json"
MAP_URL = "https://dmmradar.com/map"
STATE_FILE = Path(os.environ.get("STATE_FILE") or "/app/data/seen.json")
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL") or "45")
WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
EVENTS_WEBHOOK_URL = (os.environ.get("EVENTS_WEBHOOK_URL") or "").strip() or WEBHOOK_URL
USER_AGENT = "dmm-radar-discord/0.1 (+https://github.com/fenneh)"
WATCH_TTL = timedelta(hours=int(os.environ.get("WATCH_TTL_HOURS") or "12"))
EVENT_LEAD = timedelta(minutes=int(os.environ.get("EVENT_LEAD_MINUTES") or "10"))

DAYS = [
    {"n": 1, "date": "2026-06-06", "label": "Jun 6", "bm": (1, 1, 2, -1), "breach": "Mole Hole", "m1": "Tier 2", "m2": "Tier 4"},
    {"n": 2, "date": "2026-06-07", "label": "Jun 7", "bm": (2, 1, 2, -1), "breach": "Rogues' Castle", "m1": "Tier 4", "m2": "Tier 3"},
    {"n": 3, "date": "2026-06-08", "label": "Jun 8", "bm": (3, 1, 2, -1), "breach": "Al Kharid (Shantay Pass + Kalphite Cave area)", "m1": "Tier 3", "m2": "Tier 3"},
    {"n": 4, "date": "2026-06-09", "label": "Jun 9", "bm": (4, 2, 2, -1), "breach": "Middle of the Wilderness", "m1": "Tier 3", "m2": "Tier 2"},
    {"n": 5, "date": "2026-06-10", "label": "Jun 10", "bm": (5, 2, 3, -1), "breach": "South Varlamore (Colossal Wyrm Remains)", "m1": "Tier 3", "m2": "Tier 1"},
    {"n": 6, "date": "2026-06-12", "label": "Jun 12", "bm": (6, 2, 3, -1), "breach": "Mor Ul Rek", "m1": "Tier 2", "m2": "Tier 2"},
    {"n": 7, "date": "2026-06-13", "label": "Jun 13", "bm": (6, 2, 3, -1), "breach": "Ape Atoll", "m1": "Tier 3", "m2": "Tier 1"},
    {"n": 8, "date": "2026-06-14", "label": "Jun 14", "bm": (6, 2, 4, -1), "breach": "Port Piscarilius (bank + anglerfish area)", "m1": "Tier 2", "m2": "Tier 1"},
    {"n": 9, "date": "2026-06-15", "label": "Jun 15", "bm": (6, 2, None, -1), "breach": None, "m1": None, "m2": None},
]


def _build_schedule() -> list[tuple]:
    sched: list[tuple] = []
    for d in DAYS:
        date_str = d["date"]
        sched.append((f"bloodmoney-{date_str}", f"{date_str}T09:00:00+00:00", "bloodmoney", d))
        if d["breach"]:
            sched.append((f"breach-{date_str}", f"{date_str}T19:00:00+00:00", "breach", d))
        if d["m1"]:
            sched.append((f"mission-{date_str}-16bst", f"{date_str}T15:00:00+00:00", "mission", (d["m1"], "16:00 BST")))
        if d["m2"]:
            sched.append((f"mission-{date_str}-00bst", f"{date_str}T23:00:00+00:00", "mission", (d["m2"], "00:00 BST next day")))
    return sched


SCHEDULE = _build_schedule()

EVENT_GRACE = timedelta(hours=1)

HISCORES_URL = "https://dmmallstars3hiscores.pages.dev/"
STREAMS_URL = "https://dmmallstars.stream/"
LINKS_LINE = f"[hiscores]({HISCORES_URL}) · [streams]({STREAMS_URL})"

TEAM_COLORS = {
    "odablock_team": 0xE67E22,
    "framed_team": 0x3498DB,
    "westham_team": 0x8E44AD,
    "dino_team": 0x27AE60,
    "rhys_team": 0xE74C3C,
    "purpp_team": 0x9B59B6,
}


def fetch_payload() -> dict:
    req = urllib.request.Request(DATA_URL, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def expand(idx, data, seen=None):
    """Walk SvelteKit devalue dedup payload starting at index idx."""
    if isinstance(idx, bool) or not isinstance(idx, int):
        return idx
    if idx < 0 or idx >= len(data):
        return None
    seen = seen or set()
    if idx in seen:
        return None
    seen = seen | {idx}
    val = data[idx]
    if isinstance(val, dict):
        return {
            k: expand(v, data, seen) if isinstance(v, int) and not isinstance(v, bool) else v
            for k, v in val.items()
        }
    if isinstance(val, list):
        return [
            expand(v, data, seen) if isinstance(v, int) and not isinstance(v, bool) else v
            for v in val
        ]
    return val


def get_state() -> tuple[list[dict], dict[str, dict]]:
    payload = fetch_payload()
    nodes = payload.get("nodes") if isinstance(payload, dict) else None
    if not isinstance(nodes, list):
        raise ValueError("unexpected payload format: missing nodes list")
    node = next(
        n
        for n in nodes
        if isinstance(n, dict)
        and isinstance(n.get("data"), list)
        and n["data"]
        and isinstance(n["data"][0], dict)
        and "deathPins" in n["data"][0]
    )
    root = expand(0, node["data"])
    if not isinstance(root, dict):
        raise ValueError("unexpected payload format: expanded root is not a dict")
    teams = {
        t["id"]: t
        for t in (root.get("teams") or [])
        if isinstance(t, dict) and t.get("id") is not None
    }
    pins = [
        p
        for p in (root.get("deathPins") or [])
        if isinstance(p, dict) and p.get("id") is not None
    ]
    return pins, teams


def load_state() -> dict[str, dict]:
    if not STATE_FILE.exists():
        return {}
    try:
        raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"warning: failed to load state file {STATE_FILE}: {e!r}", flush=True)
        return {}
    if isinstance(raw, list):
        return {str(pid): {"status": "done"} for pid in raw}
    if not isinstance(raw, dict):
        print(f"warning: ignoring unexpected state format in {STATE_FILE}: {type(raw).__name__}", flush=True)
        return {}
    return raw


def save_state(state: dict[str, dict]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    to_save = dict(list(state.items())[-5000:]) if len(state) > 5000 else state
    data = json.dumps(to_save)
    fd, tmp_name = tempfile.mkstemp(dir=STATE_FILE.parent, prefix=f".{STATE_FILE.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, STATE_FILE)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def is_expired(created_at: str | None) -> bool:
    if not created_at or not isinstance(created_at, str):
        return False
    try:
        dt = datetime.fromisoformat(created_at)
    except ValueError:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt < datetime.now(timezone.utc) - WATCH_TTL


def build_embed(pin: dict, teams: dict[str, dict]) -> dict:
    killer = pin.get("killer") if isinstance(pin.get("killer"), dict) else {}
    victim = pin.get("victim") if isinstance(pin.get("victim"), dict) else {}
    killer_name = killer.get("name") or "Unknown"
    victim_name = victim.get("name") or "Unknown"
    killer_team = teams.get(killer.get("team_id"), {})
    victim_team = teams.get(victim.get("team_id"), {})

    color = TEAM_COLORS.get(killer_team.get("slug") or "", 0x95A5A6)

    def fmt(name: str, team: dict) -> str:
        t = team.get("name")
        return f"**{name}** ({t})" if t else f"**{name}**"

    desc_lines = [f"{fmt(killer_name, killer_team)} killed {fmt(victim_name, victim_team)}"]
    confirmations = pin.get("confirmations")
    if confirmations is not None:
        desc_lines.append(f"`{pin.get('status')}` · {confirmations} confirmations")
    desc_lines.append(LINKS_LINE)

    embed: dict = {
        "title": f"{killer_name} → {victim_name}",
        "url": MAP_URL,
        "description": "\n".join(desc_lines),
        "color": color,
        "footer": {"text": "dmmradar.com"},
    }
    created_at = pin.get("created_at")
    if created_at:
        embed["timestamp"] = created_at
    killer_img = killer.get("image_url")
    if isinstance(killer_img, str) and killer_img.strip():
        embed["thumbnail"] = {"url": urllib.parse.urljoin("https://dmmradar.com/", killer_img.strip())}
    return embed


def _retry_after_seconds(err: urllib.error.HTTPError, body: bytes) -> float:
    try:
        data = json.loads(body)
        if isinstance(data, dict) and data.get("retry_after") is not None:
            return max(0.0, float(data["retry_after"]))
    except (ValueError, TypeError):
        pass
    header = err.headers.get("Retry-After") if err.headers else None
    if header is not None:
        try:
            return max(0.0, float(header))
        except ValueError:
            pass
    return 1.0


def post_webhook(payload: dict, url: str | None = None, *, max_retries: int = 3) -> None:
    target = url or WEBHOOK_URL
    if not target:
        raise SystemExit("webhook url not set")
    body = json.dumps(payload).encode()
    for attempt in range(max_retries + 1):
        req = urllib.request.Request(
            target,
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                if r.status >= 300:
                    raise RuntimeError(f"discord webhook returned {r.status}: {r.read()[:300]!r}")
                return
        except urllib.error.HTTPError as e:
            try:
                err_body = e.read()[:1024]
            finally:
                e.close()
            if e.code == 429 and attempt < max_retries:
                delay = min(_retry_after_seconds(e, err_body), 30.0) + 0.25
                print(
                    f"[{time.strftime('%H:%M:%S')}] webhook 429 rate limited; retrying in {delay:.2f}s",
                    flush=True,
                )
                time.sleep(delay)
                continue
            raise RuntimeError(f"discord webhook returned {e.code}: {err_body[:300]!r}") from e


def _is_twitch_url(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host == "twitch.tv" or host.endswith(".twitch.tv")


def pick_clip_urls(pin: dict) -> list[str]:
    urls = list(
        dict.fromkeys(
            u
            for c in (pin.get("clips") or [])
            if isinstance(c, dict) and isinstance(c.get("url"), str) and (u := c["url"].strip())
        )
    )
    twitch = [u for u in urls if _is_twitch_url(u)]
    return twitch if twitch else urls


def post_clips(urls: list[str]) -> None:
    for url in urls:
        time.sleep(0.4)
        post_webhook({"content": url})


def post_pin(pin: dict, teams: dict[str, dict]) -> list[str]:
    post_webhook({"embeds": [build_embed(pin, teams)]})
    urls = pick_clip_urls(pin)
    post_clips(urls)
    return urls


def is_postable(pin: dict) -> bool:
    return pin.get("status") == "verified"


EVENT_COLORS = {
    "breach": 0xC0392B,
    "mission": 0xF1C40F,
    "bloodmoney": 0x884EA0,
}


def _lead_minutes() -> int:
    return max(0, round(EVENT_LEAD.total_seconds() / 60))


def build_event_embed(etype: str, payload) -> dict | None:
    if etype == "breach":
        d = payload
        lead = _lead_minutes()
        title = "Breach starting now" if lead == 0 else f"Breach in {lead} minute{'s' if lead != 1 else ''}"
        return {
            "title": title,
            "description": f"**{d['breach']}** at 20:00 BST\nMulti-combat for 30 minutes. Attacking a breach monster skulls you.\n\n{LINKS_LINE}",
            "color": EVENT_COLORS["breach"],
            "footer": {"text": "dmmradar.com"},
        }
    if etype == "mission":
        tier, bst = payload
        lead = _lead_minutes()
        title = (
            "Mission posting now"
            if lead == 0
            else f"Mission posting in {lead} minute{'s' if lead != 1 else ''}"
        )
        return {
            "title": title,
            "description": f"**{tier}** reward, posts at **{bst}**.\n\n{LINKS_LINE}",
            "color": EVENT_COLORS["mission"],
            "footer": {"text": "dmmradar.com"},
        }
    if etype == "bloodmoney":
        d = payload
        single, multi, breach_bm, death = d["bm"]
        breach_bm_str = "n/a" if breach_bm is None else str(breach_bm)
        breach_line = f"**{d['breach']}** at 20:00 BST" if d["breach"] else "no breach (final day)"
        missions = []
        if d["m1"]:
            missions.append(f"{d['m1']} at 16:00 BST")
        if d["m2"]:
            missions.append(f"{d['m2']} at 00:00 BST")
        missions_line = "\n".join(missions) if missions else "none listed"
        return {
            "title": f"Day {d['n']} - {d['label']}",
            "color": EVENT_COLORS["bloodmoney"],
            "fields": [
                {"name": "Blood money", "value": f"Single: **{single}**\nMulti: **{multi}**\nBreach: **{breach_bm_str}**\nDeath: **{death}**", "inline": True},
                {"name": "Breach", "value": breach_line, "inline": True},
                {"name": "Missions", "value": missions_line, "inline": False},
            ],
            "description": LINKS_LINE,
            "footer": {"text": "dmmradar.com"},
        }
    return None


def process_events(state: dict[str, dict]) -> None:
    now = datetime.now(timezone.utc)
    for eid, when_str, etype, payload in SCHEDULE:
        if eid in state:
            continue
        try:
            when = datetime.fromisoformat(when_str)
        except ValueError:
            continue
        fire_at = when - EVENT_LEAD if etype in ("breach", "mission") else when
        if fire_at > now:
            continue
        if fire_at < now - EVENT_GRACE:
            state[eid] = {"status": "missed"}
            save_state(state)
            continue
        embed = build_event_embed(etype, payload)
        if embed:
            post_webhook({"embeds": [embed]}, EVENTS_WEBHOOK_URL)
            print(f"[{time.strftime('%H:%M:%S')}] event fired: {eid}", flush=True)
        state[eid] = {"status": "fired"}
        save_state(state)
        if embed:
            time.sleep(0.4)


def _poll_pins(state: dict[str, dict]) -> None:
    pins, teams = get_state()
    pins_by_id = {str(p["id"]): p for p in pins}

    new_pins = [p for p in pins if str(p["id"]) not in state and is_postable(p)]
    new_pins.sort(key=lambda p: p.get("created_at") or "")

    watching = [pid for pid, v in state.items() if isinstance(v, dict) and v.get("status") == "watching"]
    verified_total = sum(1 for p in pins if is_postable(p))
    print(
        f"[{time.strftime('%H:%M:%S')}] poll: pins={len(pins)} verified={verified_total} "
        f"new={len(new_pins)} watching={len(watching)} state={len(state)}",
        flush=True,
    )

    for p in new_pins:
        pid = str(p["id"])
        created_at = p.get("created_at") or datetime.now(timezone.utc).isoformat()
        post_webhook({"embeds": [build_embed(p, teams)]})
        state[pid] = {"status": "watching", "created_at": created_at}
        save_state(state)
        urls = pick_clip_urls(p)
        if urls:
            post_clips(urls)
            state[pid] = {"status": "done"}
            save_state(state)
        time.sleep(0.8)

    for pid in watching:
        entry = state[pid]
        if is_expired(entry.get("created_at")):
            state[pid] = {"status": "done"}
            save_state(state)
            continue
        pin = pins_by_id.get(pid)
        if not pin:
            continue
        urls = pick_clip_urls(pin)
        if not urls:
            continue
        print(f"[{time.strftime('%H:%M:%S')}] clip arrived for {pid}: {len(urls)} url(s)", flush=True)
        post_clips(urls)
        state[pid] = {"status": "done"}
        save_state(state)
        time.sleep(0.8)


def run_once(state: dict[str, dict]) -> dict[str, dict]:
    poll_err: Exception | None = None
    try:
        _poll_pins(state)
    except Exception as e:
        poll_err = e

    try:
        process_events(state)
    except Exception as e:
        print(f"event error: {e!r}", flush=True)
        if poll_err is None:
            raise

    if poll_err is not None:
        raise poll_err
    return state


def cmd_preview(n: int = 3) -> None:
    if not WEBHOOK_URL:
        raise SystemExit("DISCORD_WEBHOOK_URL not set")
    n = max(0, n)
    pins, teams = get_state()
    verified = [p for p in pins if is_postable(p)]
    verified.sort(key=lambda p: p.get("created_at") or "", reverse=True)
    sample = list(reversed(verified[:n]))
    print(f"total pins: {len(pins)}, verified: {len(verified)}, sending {len(sample)} to preview webhook")
    for p in sample:
        post_pin(p, teams)
        time.sleep(0.8)
    print("done")


def cmd_loop() -> None:
    if not WEBHOOK_URL:
        raise SystemExit("DISCORD_WEBHOOK_URL not set")
    state = load_state()
    if not state:
        print("first run — seeding state with existing pins (won't post backlog)", flush=True)
        while True:
            try:
                pins, _ = get_state()
                state = {str(p["id"]): {"status": "done"} for p in pins if is_postable(p)}
                save_state(state)
                break
            except Exception as e:
                print(f"seed error: {e!r}", flush=True)
                time.sleep(POLL_INTERVAL)
    while True:
        try:
            state = run_once(state)
        except Exception as e:
            print(f"poll error: {e!r}", flush=True)
        time.sleep(POLL_INTERVAL)


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "loop"
    if cmd == "preview":
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 3
        cmd_preview(n)
    elif cmd == "loop":
        cmd_loop()
    elif cmd == "dump":
        pins, _ = get_state()
        print(json.dumps(pins[:3], indent=2))
    else:
        raise SystemExit(f"unknown command: {cmd}")


if __name__ == "__main__":
    main()
