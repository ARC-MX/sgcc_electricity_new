"""Run from the repository root with PYTHONPATH=scripts python -m unittest discover -s tests."""
import os
import unittest
from unittest.mock import Mock, patch

import requests

from notify import PushplusNotify, UrlPushNotify, WxPusherNotify
from sensor_updator import SensorUpdator


class WxPusherTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {
            "HASS_URL": "http://ha.invalid",
            "PUSH_TYPE": "WXPUSHER",
            "BALANCE": "5.0",
            "WXPUSHER_SPT": "SPT_example",
        }, clear=True)
        env.start()
        self.addCleanup(env.stop)
        http = patch("notify.requests.post")
        self.post = http.start()
        self.addCleanup(http.stop)
        self.response = self.post.return_value
        self.response.status_code = 200
        self.response.json.return_value = {"code": 1000, "data": [{"code": 1000}]}
        self.send = SensorUpdator().balance_notify

    def test_channel_selection(self):
        self.assertIsInstance(self.send, WxPusherNotify)
        for name, channel in [("pushplus", PushplusNotify), ("URLPUSH", UrlPushNotify)]:
            os.environ["PUSH_TYPE"] = name
            self.assertIsInstance(SensorUpdator().balance_notify, channel)
        del os.environ["PUSH_TYPE"]
        self.assertIsNone(SensorUpdator().balance_notify)

    def test_threshold_and_missing_balance(self):
        for value in [5, 5.01, None, False, "1.25", float("nan"), float("-inf")]:
            self.assertFalse(self.send("house", value))
        self.post.assert_not_called()

    def test_invalid_settings(self):
        with self.assertLogs(level="WARNING"):
            for threshold in ["", "nan", "inf", "invalid"]:
                os.environ["BALANCE"] = threshold
                self.assertFalse(self.send("house", 1))
            del os.environ["BALANCE"]
            for token in ["", "SPT_", "invalid", "SPT_a,SPT_b"]:
                os.environ["WXPUSHER_SPT"] = token
                self.assertFalse(self.send("house", 1))
        self.post.assert_not_called()

    def test_default_content(self):
        self.assertTrue(self.send("house", 4.99))
        self.post.assert_called_once_with(
            "https://wxpusher.zjiecode.com/api/send/message/simple-push",
            json={"spt": "SPT_example", "contentType": 1,
                  "content": "电费余额低于提醒阈值，请在 Home Assistant 中查看。"},
            timeout=(3, 5), allow_redirects=False,
        )

    def test_amount_opt_in(self):
        os.environ["WXPUSHER_INCLUDE_BALANCE"] = "True"
        self.assertTrue(self.send("house", -1.2))
        message = self.post.call_args.kwargs["json"]["content"]
        self.assertIn("-1.20 元", message)
        self.assertNotIn("house", message)

    def test_http_errors_and_invalid_json(self):
        with self.assertLogs(level="WARNING"):
            for status in [301, 429, 500]:
                self.response.status_code = status
                self.assertFalse(self.send("house", 0))
            self.response.json.assert_not_called()
            self.response.status_code = 200
            self.response.json.side_effect = ValueError("invalid JSON")
            self.assertFalse(self.send("house", 0))

    def test_request_and_recipient_must_both_succeed(self):
        ok = {"code": 1000}
        for body in [
            None, {}, [], {"code": 1001, "data": [ok]},
            {"code": 1000, "success": False, "data": [ok]},
            {"code": 1000, "data": [{"code": 1001}]},
            {"code": 1000, "data": [{"code": 1000, "success": False}]},
            {"code": 1000, "data": [None]}, {"code": 1000, "data": []},
            {"code": 1000, "data": [ok, ok]}, {"code": 1000, "data": ok},
        ]:
            with self.subTest(body=body), self.assertLogs(level="WARNING"):
                self.response.json.return_value = body
                self.assertFalse(self.send("house", 0))

    def test_no_secrets_in_notification_logs(self):
        self.response.json.return_value = {"code": 1001, "msg": "SPT_example"}
        with self.assertLogs(level="INFO") as logs:
            self.assertFalse(self.send("house", 4.56))
            self.post.side_effect = requests.Timeout("SPT_example")
            self.assertFalse(self.send("house", 4.56))
        for value in ["SPT_example", "house", "4.56"]:
            self.assertNotIn(value, str(logs.output))

    def test_cached_update_skips_push_and_timeout_preserves_sensor_update(self):
        updater = SensorUpdator()
        updater._save_to_cache = Mock()
        updater.update_balance = Mock()
        updater._update_tou_sensors = Mock()
        args = ("house", 0, None, None, None, None, None, None)
        updater.update_one_userid(*args, notify=False)
        self.post.assert_not_called()
        self.post.side_effect = requests.Timeout()
        with self.assertLogs(level="WARNING"):
            updater.update_one_userid(*args)
        self.post.assert_called_once()
        self.assertEqual(updater.update_balance.call_count, 2)
