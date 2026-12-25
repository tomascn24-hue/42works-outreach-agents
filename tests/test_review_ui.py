import http.client
import json
import threading
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from review_ui import seed, context, act, snapshot, make_server, open_campaign, ReviewError


class Desk(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "test.sqlite"
        seed(path)
        self.path = path
        self.c = context(path)
        self.addCleanup(self.c.db.close)
        self.s = snapshot(self.c)

    def decide(self, op, i=0, value=""):
        act(self.c, "Test reviewer", dict(op=op, id=i, value=value))
        self.assertIsNone(self.c.verify_audit_chain())

    def test_drafts(self):
        a, b, d, _ = self.s["drafts"]
        self.assertTrue(a["sources"] and a["dropped"])
        self.decide("approve", a["id"])
        with self.assertRaises((ReviewError, ValueError)):
            self.decide("approve", a["id"])
        self.decide("edit", b["id"], "A new paragraph.")
        body = self.c.db.scalar("SELECT body FROM messages WHERE id=?", (b["id"],))
        self.assertTrue("A new paragraph." in body and "Unsubscribe:" in body)
        self.decide("reject", d["id"], "Missing context")
        self.assertEqual(len(snapshot(self.c)["drafts"]), 1)
        self.assertEqual(snapshot(self.c)["metrics"]["sent"], 3)

    def test_reply(self):
        self.decide("reply", self.s["replies"][0]["id"], "opt_out")
        self.assertFalse(snapshot(self.c)["replies"])
        self.assertTrue(self.c.is_suppressed(self.s["replies"][0]["from_email"]))

    def test_learning(self):
        self.decide("accept", self.s["proposals"][0]["id"])
        self.assertGreater(self.c.settings_version, self.s["version"])

    def test_decline(self):
        self.decide("decline", self.s["proposals"][0]["id"])
        self.assertFalse(snapshot(self.c)["proposals"])
        self.assertEqual(self.c.settings_version, self.s["version"])

    def test_exceptions(self):
        self.assertFalse(self.s["metrics"]["breaches"])
        self.decide("retry", self.s["leads"][0]["id"])
        self.decide("resolve", self.s["stuck"][0]["id"], "not_sent")
        self.assertFalse(snapshot(self.c)["stuck"] or snapshot(self.c)["leads"])

    def test_pause(self):
        self.decide("pause", self.c.settings_version, "Review incident")
        self.assertTrue(snapshot(self.c)["paused"])
        self.decide("resume", self.c.settings_version, "Resolved")
        self.assertFalse(snapshot(self.c)["paused"])

    def test_attribution(self):
        with self.assertRaises(ValueError):
            act(self.c, "", dict(op="approve", id=4))
        self.decide("approve", 4)
        self.assertEqual(snapshot(self.c)["audit"][0]["actor"], "Test reviewer")

    def test_batch(self):
        act(self.c, "Lou", {"op": "batch", "ids": [4, 5]})
        s = snapshot(self.c)
        self.assertEqual([x["id"] for x in s["drafts"]], [6, 7])
        self.assertEqual([x["actor"] for x in s["audit"][:2]], ["Lou", "Lou"])
        self.assertEqual(s["metrics"]["sent"], 3)

    def test_batch_is_atomic(self):
        self.decide("approve", 5)
        with self.assertRaises((ReviewError, ValueError)):
            act(self.c, "Lou", {"op": "batch", "ids": [4, 5]})
        self.assertEqual(snapshot(self.c)["drafts"][0]["id"], 4)

    def test_pause_blocks_send(self):
        from outreach.agents.sending import SendingAgent
        from outreach.mailer import DryRunMailer
        self.decide("approve", 4)
        self.decide("pause", self.c.settings_version, "Check list")
        SendingAgent(self.c, DryRunMailer()).send_due()
        self.assertEqual(snapshot(self.c)["metrics"]["sent"], 3)


class Server(unittest.TestCase):
    """The HTTP side: who may call it, and the --db mode that opens a real campaign."""

    def start(self, demo):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "campaign.sqlite3"
        seed(self.path)
        self.server = make_server(self.path, demo)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, method="POST", path="/api", cookie="", headers=None, **data):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        self.addCleanup(conn.close)
        sent = {"Origin": "http://" + self.server.host, "Content-Type": "application/json", "Cookie": cookie}
        conn.request(method, path, json.dumps(data) if method == "POST" else None, {**sent, **(headers or {})})
        response = conn.getresponse()
        return response.status, response.read(), response.getheader("Set-Cookie")

    def login(self):
        status, _, cookie = self.call(op="login", name="Lou", key=self.server.key)
        self.assertEqual(status, 200)
        return cookie.split(";")[0]

    def test_needs_the_access_code_and_the_right_origin(self):
        self.start(demo=True)
        self.assertEqual(self.call(op="state")[0], 401)
        self.assertEqual(self.call(op="login", name="Lou", key="wrong")[0], 401)
        self.assertEqual(self.call(op="state", headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.call(op="state", headers={"Host": "evil.example"})[0], 403)
        cookie = self.login()
        self.assertEqual(self.call(op="state", cookie=cookie)[0], 200)
        self.assertEqual(self.call(op="logout", cookie=cookie)[0], 200)
        self.assertEqual(self.call(op="approve", id=4, cookie=cookie)[0], 401)

    def test_campaign_decisions_are_saved_under_the_signed_in_name(self):
        self.start(demo=False)
        self.assertIn(b'data-mode="campaign"', self.call("GET", "/")[1])
        status, _, _ = self.call(op="approve", id=4, cookie=self.login(), user="Someone else")
        self.assertEqual(status, 200)
        c = context(self.path)
        self.addCleanup(c.db.close)
        row = c.db.one("SELECT status, reviewer FROM messages WHERE id=4")
        self.assertEqual((row["status"], row["reviewer"]), ("approved", "Lou"))

    def test_forms_send_their_own_name(self):
        # form.id returns the hidden field named "id", so every form was refused as "Unknown decision".
        self.assertNotIn("event.target.id", (Path(__file__).parents[1] / "ui" / "app.js").read_text(encoding="utf-8").replace(
            "// Not event.target.id", ""))

    def test_demo_page_says_it_is_a_demo(self):
        self.start(demo=True)
        self.assertIn(b'data-mode="demo"', self.call("GET", "/")[1])


class OpenCampaign(unittest.TestCase):
    setUp = Desk.setUp

    def test_opens_a_campaign_and_refuses_anything_else(self):
        self.assertEqual(open_campaign(self.path), self.path)
        missing = self.path.with_name("typo.sqlite3")
        with self.assertRaises(ValueError):
            open_campaign(missing)
        self.assertFalse(missing.exists())
        text = self.path.with_name("notes.txt")
        text.write_text("not a database, just some text that is long enough" * 30)
        with self.assertRaises(ValueError):
            open_campaign(text)

    def test_real_mode_never_invents_a_provider_id(self):
        self.c.db.execute("UPDATE messages SET provider='smtp', message_id_header='<real@x>' WHERE id=?",
                          (self.s["stuck"][0]["id"],))
        act(self.c, "Lou", {"op": "resolve", "id": self.s["stuck"][0]["id"], "value": "sent"}, demo=False)
        self.assertEqual(self.c.db.scalar("SELECT provider_id FROM messages WHERE id=?",
                                          (self.s["stuck"][0]["id"],)), "<real@x>")
