import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import balance as b


def settings():
    return b.config(
        json.loads(Path(__file__).with_name("config.example.json").read_text(encoding="utf8"))
    )


class Tests(unittest.TestCase):
    def setUp(self):
        self.cfg = settings()
        self.cfg["sites"] = self.cfg["sites"][:1]
        self.db = b.open_db(":memory:")
        self.addCleanup(self.db.close)
        self.called = []

    def step(self, v, db=None):
        return b.cycle(
            self.cfg,
            db or self.db,
            lambda s: ("wallet", b.amount(v)),
            lambda ch, subject, body: self.called.append((ch["id"], subject, body)),
        )

    def test_wallet(self):
        self.assertEqual(b.parse({"data": {"unit": "USD", "balance": -1}}), ("wallet", -1))
        self.assertEqual(b.parse({"unit": "USD", "balance": 0}), ("wallet", 0))

    def test_quota(self):
        self.assertEqual(
            b.parse({"unit": "USD", "mode": "quota_limited", "quota": {"remaining": 9}}),
            ("quota", 9),
        )

    def test_subscription(self):
        self.assertEqual(
            b.parse({"unit": "USD", "subscription": {}, "remaining": 9}), ("subscription", 9)
        )

    def test_usage_032_subscription_window(self):
        response = {
            "mode": "unrestricted", "unit": "USD", "isValid": True, "remaining": 1.75,
            "subscription": {"daily_usage_usd": 4, "weekly_usage_usd": 45.25,
                             "weekly_window_start": "2026-01-05T00:00:00Z"},
        }
        self.assertEqual(b.parse(response), ("subscription", b.D("1.75")))
        for value in (None, -1):
            with self.assertRaises(b.Invalid):
                b.parse(dict(response, remaining=value))

    def test_usage_032_exhausted_and_expired(self):
        response = {
            "mode": "quota_limited", "unit": "USD", "isValid": True,
            "status": "quota_exhausted", "quota": {"unit": "USD", "remaining": 0},
        }
        self.assertEqual(b.parse(response), ("quota", 0))
        with self.assertRaises(b.Invalid):
            b.parse(dict(response, status="expired"))

    def test_usage_032_rate_window_is_not_a_wallet(self):
        with self.assertRaises(b.Invalid):
            b.parse({"mode": "quota_limited", "isValid": True, "unit": "USD",
                     "rate_limits": [{"window": "5h", "remaining": 19}]})

    def test_failure_envelope(self):
        data = {"unit": "USD", "balance": 1}
        for envelope in (
            {"code": 401},
            {"error": "missing"},
            {"success": False},
            {"code": True},
            {"isValid": False},
            {"status": "expired"},
        ):
            with self.assertRaises(b.Invalid):
                b.parse(dict(envelope, data=data))
            with self.assertRaises(b.Invalid):
                b.parse({"data": dict(data, **envelope)})
        for code in (0, 200):
            self.assertEqual(b.parse({"code": code, "data": data}), ("wallet", 1))

    def test_quota_unit(self):
        with self.assertRaises(b.Invalid):
            b.parse(
                {"mode": "quota_limited", "unit": "USD", "quota": {"remaining": 2, "unit": "CNY"}}
            )

    @patch.dict(
        os.environ,
        {
            "MAIL_USER": "fixture",
            "MAIL_PASSWORD": "fixture",
            "MAIL_FROM": "from@example.org",
            "MAIL_TO": "to@example.org",
        },
    )
    @patch.object(b.smtplib, "SMTP")
    def test_starttls(self, client):
        conn = client.return_value.__enter__.return_value
        conn.send_message.return_value = {}
        b.send(dict(self.cfg["channels"][1], starttls=True, port=587), "test", "body")
        self.assertEqual([m[0] for m in conn.method_calls], ["starttls", "login", "send_message"])

    def test_invalid_unknown(self):
        for v in (
            None,
            {"unit": "USD", "subscription": {}, "remaining": -1},
            {"unit": "CNY", "balance": 5},
            {"unit": "USD", "balance": 3, "isValid": False},
            {"unit": "USD", "balance": True},
            {"unit": "USD", "balance": float("nan")},
            {"unit": "USD", "balance": "0"},
            {},
        ):
            with self.assertRaises(b.Invalid):
                b.parse(v)

    def test_warning_critical_recovery(self):
        for value in [150, 100, 99, 40, 39, 60, 40, 101, 95]:
            self.step(value)
        self.assertEqual(
            [x[1].split("]")[0] for x in self.called if x[0] == "ops"],
            ["[普通预警", "[紧急预警", "[紧急预警", "[余额恢复", "[普通预警"],
        )

    def test_direct_critical(self):
        self.step(3)
        self.assertEqual(len(self.called), 2)
        self.assertTrue(all("紧急" in x[1] for x in self.called))

    def test_failed_channel_only_retries(self):
        def send(ch, *args):
            if ch["id"] == "email":
                raise RuntimeError("sensitive")

        r = b.cycle(self.cfg, self.db, lambda s: ("wallet", 3), send)
        self.assertEqual(r["errors"], 1)
        self.assertNotIn("sensitive", json.dumps(r))
        self.step(2)
        self.assertEqual([x[0] for x in self.called], ["email"])

    def test_dry_run(self):
        r = b.cycle(self.cfg, None, lambda s: ("wallet", 3), lambda *args: self.fail())
        self.assertFalse(r["notify"])
        self.assertEqual(r["sites"][0]["level"], "紧急预警")

    def test_unreachable_is_not_recovery(self):
        self.step(22)

        def bad(s):
            raise OSError("not for logs")

        r = b.cycle(self.cfg, self.db, bad)
        self.assertNotIn("not for logs", json.dumps(r))
        self.assertEqual(r["errors"], 1)
        self.step(22)
        self.assertEqual(len(self.called), 2)

    def test_different_source(self):
        self.assertEqual(b.cycle(self.cfg, self.db, lambda s: ("quota", 20))["errors"], 1)

    def test_persistence(self):
        with tempfile.TemporaryDirectory() as path:
            target = Path(path) / "test.sqlite3"
            for value in [25, 23, 120]:
                db = b.open_db(target)
                try:
                    self.step(value, db)
                finally:
                    db.close()
        self.assertEqual(len(self.called), 4)

    def test_validation(self):
        for url in [
            "http://invalid.example.org",
            "https://example.org/?x=1",
            "https://user@example.org",
        ]:
            with self.assertRaises(b.Invalid):
                b.address(url)
        self.cfg["sites"][0]["critical"] = 200
        with self.assertRaises(b.Invalid):
            b.config(self.cfg)
        obj = settings()
        obj["sites"][0]["id"] = obj["sites"][1]["id"]
        with self.assertRaises(b.Invalid):
            b.config(obj)

    @patch.dict(os.environ, {"UPSTREAM_KEY": "fixture"})
    @patch.object(b, "request", return_value={"unit": "USD", "balance": 2})
    def test_http_contract(self, req):
        site = self.cfg["sites"][0]
        for suffix in ("", "/v1/", "/v1/usage"):
            site["url"] = "https://example.org" + suffix
            self.assertEqual(b.fetch(site), ("wallet", 2))
            self.assertEqual(req.call_args.args[0], "https://example.org/v1/usage?days=1")

    @patch.dict(os.environ, {"ALERT_ROBOT_URL": "https://example.org/hook"})
    @patch.object(b, "request")
    def test_robot_ack(self, req):
        req.return_value = {"errcode": 2}
        with self.assertRaises(b.Invalid):
            b.send(self.cfg["channels"][0], "t", "b")
        req.return_value = {"errcode": 0}
        b.send(self.cfg["channels"][0], "t", "b")

    @patch.dict(
        os.environ,
        {
            "MAIL_USER": "fixture",
            "MAIL_PASSWORD": "fixture",
            "MAIL_FROM": "from@example.org",
            "MAIL_TO": "to@example.org",
        },
    )
    @patch.object(b.smtplib, "SMTP_SSL")
    def test_mail(self, client):
        conn = client.return_value.__enter__.return_value
        conn.send_message.return_value = {}
        b.send(self.cfg["channels"][1], "test", "body")
        conn.send_message.assert_called_once()
        conn.login.assert_called_once()


if __name__ == "__main__":
    unittest.main()
