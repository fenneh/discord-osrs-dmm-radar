# discord-osrs-dmm-radar

A small Python script that polls [dmmradar.com/map](https://dmmradar.com/map) for verified Deadman Allstars death pins and posts them to a Discord webhook, plus scheduled reminders for breaches, missions, and daily blood money multipliers.

It only uses the Python standard library (3.12+), so there's nothing to install.

## Running it

```bash
python3 dmm.py dump                              # print the first 3 parsed pins as JSON
DISCORD_WEBHOOK_URL=... python3 dmm.py preview 3 # post the 3 most recent verified pins
DISCORD_WEBHOOK_URL=... python3 dmm.py loop      # run the polling loop
```

Running `python3 dmm.py` with no arguments defaults to `loop`.

On the first run (when the state file doesn't exist yet), `loop` seeds the state file with every currently verified pin so it doesn't flood your channel with old deaths.

If you'd rather run it in Docker, mount a volume on `/app/data` so seen pins survive restarts:

```bash
docker build -t dmm-radar .
docker run -d --restart unless-stopped \
  -e DISCORD_WEBHOOK_URL=... \
  -v dmm-radar-data:/app/data \
  dmm-radar
```

## How it works

Every 45 seconds it fetches the SvelteKit `/map/__data.json` route, unpacks the devalue payload, and looks for pins with `status == "verified"` that aren't in the state file yet.

Each death gets one Discord embed (player names, teams, team colour, confirmation count, and links to the hiscores and streams), followed by one message per clip URL so Discord renders the inline video player. Twitch clips take priority when present, falling back to whatever else is attached (usually Kick).

Clips often turn up on dmmradar a bit after a pin is verified. If a pin has no clips when it first posts, the script marks it as `watching` and keeps checking for up to 12 hours, posting the clips as follow-up messages once they land.

The same poll loop also fires scheduled embeds for the Season 3 calendar (June 6-15, 2026): a daily blood money and schedule summary at 09:00 UTC, plus 10-minute warnings before breaches and missions. Any scheduled event that's already more than an hour past its time gets marked missed instead of posting late.

## Environment variables

- `DISCORD_WEBHOOK_URL` - required for `loop` and `preview`
- `EVENTS_WEBHOOK_URL` - optional separate webhook for breach, mission, and blood money embeds (falls back to `DISCORD_WEBHOOK_URL`)
- `POLL_INTERVAL` - seconds between polls, default `45`
- `STATE_FILE` - JSON file for seen pins and fired events, default `/app/data/seen.json`
- `WATCH_TTL_HOURS` - how long to keep checking clipless pins for late clips, default `12`
- `EVENT_LEAD_MINUTES` - minutes before breaches and missions to send the reminder, default `10`

## Notes

`/map/__data.json` is an undocumented SvelteKit route, so if dmmradar restructures the page the parser in `dmm.py` will break and need a quick patch.

The event schedule (`DAYS`) and team colours (`TEAM_COLORS`) are hardcoded in `dmm.py` for the June 2026 DMM Allstars run, so they'll need updating if you reuse this for a later season.

- [`AGENTS.md`](AGENTS.md) - repo layout and gotchas for coding agents working in here
