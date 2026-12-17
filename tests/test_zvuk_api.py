import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from zvuk_api import DeviceLimitExceeded, SessionConfig, ZvukAuthError, ZvukClient
from zvuk_api.cli import main
from zvuk_api.client import AUTH_REFRESH_URL, GRAPHQL_URL, PROFILE_URL


def encoded(payload):
    return json.dumps(payload).encode("utf-8")


def profile():
    return encoded({"result": {"is_anonymous": False, "token": "test-profile-token"}})


def stream_result(**urls):
    hls = urls.pop("hls", None)
    return encoded({"data": {"mediaContents": [{"stream": urls, "streamV3": {"hls": hls}}]}})


class PortTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict("os.environ", {}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.preview = "https://example.test/preview.mp3"
        self.full = "https://example.test/full.m3u8"

    def browser_client(self):
        return ZvukClient(SessionConfig(browser_token="test-profile-token", device_id="test-device"))

    def test_browser_session_uses_existing_token_without_refresh(self):
        client = self.browser_client()
        answer = stream_result(high=self.preview, hls=self.full, preview=self.preview)
        with patch.object(client, "_send", side_effect=[profile(), answer, ZvukAuthError("expired")]) as send:
            self.assertEqual(client.stream_for("1").url, self.full)
            self.assertTrue(client.account_session)
            self.assertEqual(client.stream_for("1").url, self.full)
            with self.assertRaises(ZvukAuthError):
                client.stream_for("2")
            self.assertFalse(client.account_session)
        self.assertEqual([call.args[0] for call in send.call_args_list], [PROFILE_URL, GRAPHQL_URL, GRAPHQL_URL])
        for call in send.call_args_list:
            self.assertEqual(call.args[2]["X-Auth-Token"], "test-profile-token")
            self.assertEqual(call.args[2]["X-Device-Id"], "test-device")

    def test_anonymous_stream_uses_preview_and_retries_only_once_on_401(self):
        client = ZvukClient(SessionConfig(device_id="test-device"))
        answer = stream_result(high=self.preview, hls=self.full, preview=self.preview)
        with patch.object(client, "_send", side_effect=[b"", ZvukAuthError("expired"), b"", answer]) as send:
            self.assertTrue(client.stream_for("1").is_preview)
        self.assertEqual([call.args[0] for call in send.call_args_list],
                         [AUTH_REFRESH_URL, GRAPHQL_URL, AUTH_REFRESH_URL, GRAPHQL_URL])

    def test_unconfirmed_browser_account_is_not_refreshed(self):
        client = self.browser_client()
        answer = encoded({"result": {"is_anonymous": True, "is_registered": True}})
        with patch.object(client, "_send", return_value=answer) as send:
            with self.assertRaises(ZvukAuthError):
                client.stream_for("1")
        send.assert_called_once()
        self.assertEqual(send.call_args.args[0], PROFILE_URL)
        self.assertFalse(client.account_session)

    def test_device_limit_does_not_retry_or_rotate_device_id(self):
        client = self.browser_client()
        answer = encoded({"errors": [{"message": " Device id limit exceeded "}]})
        with patch.object(client, "_send", side_effect=[profile(), answer]) as send:
            with self.assertRaises(DeviceLimitExceeded):
                client.stream_for("1")
        self.assertEqual([call.args[0] for call in send.call_args_list], [PROFILE_URL, GRAPHQL_URL])

    def test_signing_out_discards_cached_account_stream(self):
        client = self.browser_client()
        account = stream_result(high=self.full, preview=self.preview)
        guest = stream_result(preview=self.preview)
        with patch.object(client, "_send", side_effect=[profile(), account, b"", guest]) as send:
            self.assertFalse(client.stream_for("1").is_preview)
            client.sign_out()
            self.assertTrue(client.stream_for("1").is_preview)
        self.assertNotIn("X-Auth-Token", send.call_args.args[2])

    def test_recent_items_follow_the_desktop_player_mapping(self):
        client = self.browser_client()
        artist = {"id": "1", "title": "Кино", "coverV1": {"src": "cover"}, "image": {"palette": []}}
        rows = [
            {"__typename": "Artist", **artist},
            {"__typename": "RadioArtist", "artist": artist},
            {"__typename": "RadioTrack", "track": {"id": "1", "title": "Песня"}},
            {"__typename": "PersonalWave"},
            {"__typename": "FavoriteTracks"},
            {"__typename": "Unsupported"},
        ]
        answer = {"listeningRecentV1": [{"mediaContent": row} for row in rows]}
        with patch.object(client, "execute", return_value=answer) as execute:
            items = client.listening_items()
            self.assertEqual([(item.kind, item.id) for item in items],
                             [("artist", "1"), ("track", "1"), ("wave", "wave"), ("favorites", "favorites")])
            self.assertEqual(items[0].image_url, "cover")
            execute.return_value = {"getTracks": [None, {"id": "1", "title": "Песня"}]}
            self.assertEqual(client.listening_tracks(items[1])[0]["title"], "Песня")
            execute.assert_called_with("getShortsTracksInfo", {"ids": ["1"]})

    def test_default_device_is_reused_and_cli_profile_omits_the_token(self):
        with tempfile.TemporaryDirectory() as state, patch.dict("os.environ", {
            "LOCALAPPDATA": state, "XDG_STATE_HOME": state, "ZVUK_BROWSER_TOKEN": "test-profile-token",
        }):
            requests = []

            def send(url, data, headers):
                self.assertEqual(url, PROFILE_URL)
                requests.append(headers["X-Device-Id"])
                return profile()

            output = io.StringIO()
            with patch.object(ZvukClient, "_send", side_effect=send), redirect_stdout(output):
                self.assertEqual(main(["profile"]), 0)
                self.assertEqual(main(["profile"]), 0)
            self.assertEqual(requests[0], requests[1])
            saved = Path(state, "SenkoFlowerSDK", "device-id").read_text(encoding="ascii").strip()
            self.assertEqual(saved, requests[0])
            self.assertEqual(output.getvalue().count('"signed_in": true'), 2)
            self.assertNotIn("test-profile-token", output.getvalue())
