"""Unit tests for dmm.py using Python standard library only."""

from __future__ import annotations

import email.message
import io
import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import dmm


class ExpandAndGetStateTests(unittest.TestCase):
    def test_expand_preserves_booleans_and_handles_cycles_and_bounds(self) -> None:
        data = [
            {"flag_true": True, "flag_false": False, "nested": 1, "missing": -1, "oob": 99},
            [True, False, 2, 0],
            "ok",
        ]
        result = dmm.expand(0, data)
        self.assertIs(result["flag_true"], True)
        self.assertIs(result["flag_false"], False)
        self.assertIsNone(result["missing"])
        self.assertIsNone(result["oob"])
        self.assertEqual(result["nested"], [True, False, "ok", None])
        self.assertIs(dmm.expand(True, data), True)
        self.assertIs(dmm.expand(False, data), False)

    def test_get_state_skips_nodes_with_empty_data_list(self) -> None:
        payload = {
            "nodes": [
                {"type": "data", "data": []},
                None,
                {
                    "type": "data",
                    "data": [
                        {"deathPins": 1, "teams": 2},
                        [3, -1],
                        [4, -1],
                        {"id": 5, "status": 6},
                        {"id": 7, "name": 8},
                        "pin-1",
                        "verified",
                        "team-1",
                        "Team One",
                    ],
                },
            ]
        }
        with mock.patch.object(dmm, "fetch_payload", return_value=payload):
            pins, teams = dmm.get_state()
        self.assertEqual(pins, [{"id": "pin-1", "status": "verified"}])
        self.assertEqual(teams, {"team-1": {"id": "team-1", "name": "Team One"}})


class StatePersistenceTests(unittest.TestCase):
    def test_save_and_load_state_atomic_and_truncates_at_5000(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "sub" / "seen.json"
            with mock.patch.object(dmm, "STATE_FILE", state_path):
                state = {f"pin-{i}": {"status": "done"} for i in range(5005)}
                dmm.save_state(state)
                loaded = dmm.load_state()
                self.assertEqual(len(loaded), 5000)
                self.assertNotIn("pin-0", loaded)
                self.assertIn("pin-5004", loaded)
                # Ensure no stray temp files remain
                self.assertEqual(list(state_path.parent.iterdir()), [state_path])

    def test_load_state_handles_legacy_list_corrupt_json_and_non_dict(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "seen.json"
            with mock.patch.object(dmm, "STATE_FILE", state_path):
                state_path.write_text(json.dumps(["a", 2]), encoding="utf-8")
                self.assertEqual(
                    dmm.load_state(),
                    {"a": {"status": "done"}, "2": {"status": "done"}},
                )

                state_path.write_text("{broken json", encoding="utf-8")
                self.assertEqual(dmm.load_state(), {})

                state_path.write_text("null", encoding="utf-8")
                self.assertEqual(dmm.load_state(), {})


class ExpirationTests(unittest.TestCase):
    def test_is_expired_handles_naive_aware_and_invalid_timestamps(self) -> None:
        old_naive = (datetime.now(timezone.utc) - timedelta(hours=13)).replace(tzinfo=None).isoformat()
        recent_naive = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(tzinfo=None).isoformat()
        old_z = (datetime.now(timezone.utc) - timedelta(hours=13)).strftime("%Y-%m-%dT%H:%M:%SZ")

        with mock.patch.object(dmm, "WATCH_TTL", timedelta(hours=12)):
            self.assertTrue(dmm.is_expired(old_naive))
            self.assertFalse(dmm.is_expired(recent_naive))
            self.assertTrue(dmm.is_expired(old_z))
            self.assertFalse(dmm.is_expired(None))
            self.assertFalse(dmm.is_expired("not-a-timestamp"))


class EmbedAndClipTests(unittest.TestCase):
    def test_build_embed_handles_relative_and_absolute_image_urls_and_missing_timestamp(self) -> None:
        teams = {"t1": {"id": "t1", "name": "Oda", "slug": "odablock_team"}}
        pin_rel = {
            "id": "1",
            "status": "verified",
            "killer": {"name": "Alice", "team_id": "t1", "image_url": "/img/a.png"},
            "victim": {"name": "Bob"},
        }
        embed_rel = dmm.build_embed(pin_rel, teams)
        self.assertEqual(embed_rel["thumbnail"]["url"], "https://dmmradar.com/img/a.png")
        self.assertNotIn("timestamp", embed_rel)

        pin_abs = {
            "id": "2",
            "status": "verified",
            "created_at": "2026-06-06T12:00:00Z",
            "killer": {"name": "Alice", "image_url": "https://cdn.example.com/a.png"},
            "victim": {"name": "Bob"},
        }
        embed_abs = dmm.build_embed(pin_abs, teams)
        self.assertEqual(embed_abs["thumbnail"]["url"], "https://cdn.example.com/a.png")
        self.assertEqual(embed_abs["timestamp"], "2026-06-06T12:00:00Z")

    def test_pick_clip_urls_prefers_twitch_hosts_and_deduplicates(self) -> None:
        pin = {
            "clips": [
                None,
                {"url": "https://kick.com/clip?ref=twitch.tv"},
                {"url": "https://not-twitch.tv/clip/1"},
                {"url": "https://clips.twitch.tv/ClipOne"},
                {"url": "https://clips.twitch.tv/ClipOne "},
            ]
        }
        self.assertEqual(dmm.pick_clip_urls(pin), ["https://clips.twitch.tv/ClipOne"])

        fallback_pin = {
            "clips": [
                {"url": "https://kick.com/clip?ref=twitch.tv"},
                {"url": "https://kick.com/clip?ref=twitch.tv"},
            ]
        }
        self.assertEqual(dmm.pick_clip_urls(fallback_pin), ["https://kick.com/clip?ref=twitch.tv"])

    def test_build_event_embed_reflects_event_lead_minutes(self) -> None:
        day = dmm.DAYS[0]
        with mock.patch.object(dmm, "EVENT_LEAD", timedelta(minutes=10)):
            self.assertEqual(dmm.build_event_embed("breach", day)["title"], "Breach in 10 minutes")
            self.assertEqual(
                dmm.build_event_embed("mission", ("Tier 2", "16:00 BST"))["title"],
                "Mission posting in 10 minutes",
            )
        with mock.patch.object(dmm, "EVENT_LEAD", timedelta(minutes=1)):
            self.assertEqual(dmm.build_event_embed("breach", day)["title"], "Breach in 1 minute")
            self.assertEqual(
                dmm.build_event_embed("mission", ("Tier 2", "16:00 BST"))["title"],
                "Mission posting in 1 minute",
            )
        with mock.patch.object(dmm, "EVENT_LEAD", timedelta(minutes=0)):
            self.assertEqual(dmm.build_event_embed("breach", day)["title"], "Breach starting now")
            self.assertEqual(
                dmm.build_event_embed("mission", ("Tier 2", "16:00 BST"))["title"],
                "Mission posting now",
            )


class WebhookRetryTests(unittest.TestCase):
    def _make_http_error(self, code: int, body: bytes, headers: dict[str, str] | None = None) -> urllib.error.HTTPError:
        hdrs = email.message.Message()
        for k, v in (headers or {}).items():
            hdrs[k] = v
        return urllib.error.HTTPError(
            "https://discord.example/webhook",
            code,
            "error",
            hdrs,
            io.BytesIO(body),
        )

    def test_post_webhook_retries_429_and_succeeds(self) -> None:
        err_429 = self._make_http_error(429, b'{"retry_after": 0.5}')
        ok_resp = mock.MagicMock()
        ok_resp.status = 204
        ok_resp.__enter__.return_value = ok_resp
        ok_resp.__exit__.return_value = False

        with (
            mock.patch.object(dmm.urllib.request, "urlopen", side_effect=[err_429, ok_resp]) as urlopen_mock,
            mock.patch.object(dmm.time, "sleep") as sleep_mock,
        ):
            dmm.post_webhook({"content": "hi"}, url="https://discord.example/webhook")

        self.assertEqual(urlopen_mock.call_count, 2)
        sleep_mock.assert_called_once_with(0.75)

    def test_post_webhook_surfaces_body_on_non_retryable_http_error(self) -> None:
        err_400 = self._make_http_error(400, b'{"message": "Invalid Form Body"}')
        with mock.patch.object(dmm.urllib.request, "urlopen", side_effect=err_400):
            with self.assertRaises(RuntimeError) as ctx:
                dmm.post_webhook({"content": "bad"}, url="https://discord.example/webhook")
        self.assertIn("400", str(ctx.exception))
        self.assertIn("Invalid Form Body", str(ctx.exception))


class RunOnceResilienceTests(unittest.TestCase):
    def test_clip_failure_does_not_repost_embed_on_next_poll(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "seen.json"
            pin = {
                "id": 42,
                "status": "verified",
                "killer": {"name": "A"},
                "victim": {"name": "B"},
                "clips": [{"url": "https://clips.twitch.tv/TestClip"}],
            }
            state: dict[str, dict] = {}
            posted_embeds = 0
            posted_clips = 0

            def fake_post_webhook(payload: dict, url: str | None = None) -> None:
                nonlocal posted_embeds, posted_clips
                if "embeds" in payload:
                    posted_embeds += 1
                    return
                posted_clips += 1
                if posted_clips == 1:
                    raise RuntimeError("transient clip failure")

            with (
                mock.patch.object(dmm, "STATE_FILE", state_path),
                mock.patch.object(dmm, "get_state", return_value=([pin], {})),
                mock.patch.object(dmm, "post_webhook", side_effect=fake_post_webhook),
                mock.patch.object(dmm, "process_events"),
                mock.patch.object(dmm.time, "sleep"),
            ):
                with self.assertRaises(RuntimeError):
                    dmm.run_once(state)

                # Embed was recorded in watching state with fallback created_at so it won't re-post
                saved = dmm.load_state()
                self.assertEqual(saved["42"]["status"], "watching")
                self.assertTrue(saved["42"]["created_at"])

                # Next poll retries only the clip and marks done
                dmm.run_once(state)
                self.assertEqual(posted_embeds, 1)
                self.assertEqual(posted_clips, 2)
                self.assertEqual(dmm.load_state()["42"]["status"], "done")

    def test_events_still_process_when_pin_fetch_fails(self) -> None:
        state: dict[str, dict] = {}
        with (
            mock.patch.object(dmm, "get_state", side_effect=RuntimeError("dmmradar down")),
            mock.patch.object(dmm, "process_events") as events_mock,
        ):
            with self.assertRaises(RuntimeError) as ctx:
                dmm.run_once(state)
        self.assertIn("dmmradar down", str(ctx.exception))
        events_mock.assert_called_once_with(state)

    def test_cmd_preview_clamps_negative_count_and_requires_webhook(self) -> None:
        with mock.patch.object(dmm, "WEBHOOK_URL", ""):
            with self.assertRaises(SystemExit):
                dmm.cmd_preview(1)

        pins = [{"id": "1", "status": "verified", "created_at": "2026-06-06T12:00:00Z"}]
        with (
            mock.patch.object(dmm, "WEBHOOK_URL", "https://discord.example/webhook"),
            mock.patch.object(dmm, "get_state", return_value=(pins, {})),
            mock.patch.object(dmm, "post_pin") as post_pin_mock,
        ):
            dmm.cmd_preview(-1)
        post_pin_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
