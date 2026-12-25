"""Tests of the public endpoints, over real HTTP and against the agents' own code.

    python -m unittest discover -s tests

If the repository is not next to this folder, set OUTREACH_REPO to where it is.
"""
import contextlib
import http.client
import io
import socket
import sqlite3
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import public_server  # noqa: E402

REPO = public_server.load_outreach()
sys.path.insert(0, str(REPO / "tests"))

import rehearsal  # noqa: E402
import test_agents  # noqa: E402
from outreach.agents.reporting import ReportingAgent  # noqa: E402
from outreach.db import DB  # noqa: E402
from outreach.integration import TRACKING_PIXEL  # noqa: E402

UNKNOWN = "A" * 32


class ServerCase(test_agents.Base):
    def setUp(self):
        super().setUp()
        settings = self.ctx.settings
        settings["open_tracking_base_url"] = "https://demo.example.test/o/"
        self.ctx.save_settings(settings, "test", "tracking on")
        self.db_path = Path(self.tmp.name) / "t.sqlite3"
        self.log = io.StringIO()
        self.use(contextlib.redirect_stderr(self.log))
        self.start()

    def use(self, manager):  # enterContext only exists from Python 3.11
        manager.__enter__()
        self.addCleanup(manager.__exit__, None, None, None)

    def start(self):
        self.server = public_server.PublicServer(("127.0.0.1", 0), self.db_path)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def tearDown(self):
        self.stop()
        super().tearDown()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=40)
        try:
            conn.request(method, path, body, headers or {})
            response = conn.getresponse()
            return response.status, response.headers, response.read()
        finally:
            conn.close()

    def raw(self, data):
        with socket.create_connection(("127.0.0.1", self.server.server_port), timeout=10) as sock:
            sock.sendall(data)
            sock.shutdown(socket.SHUT_WR)
            chunks = []
            while chunk := sock.recv(4096):
                chunks.append(chunk)
        return b"".join(chunks)

    def sent_message(self):
        lead_id, message_id = self.approved_message()
        self.assertEqual(self.orch.sender.send_one(message_id), "sent")
        return lead_id, message_id

    def token(self, lead_id=1):
        return self.get_lead(lead_id)["unsubscribe_token"]

    def audit_count(self):
        return self.ctx.db.scalar("SELECT COUNT(*) FROM audit_log")


class UnsubscribeTests(ServerCase):
    def test_get_shows_the_button_and_changes_nothing(self):
        lead_id, message_id = self.approved_message()
        before = self.audit_count()
        for method in ("GET", "HEAD"):
            status, _, body = self.request(method, f"/u/{self.token()}")
            self.assertEqual(status, 200)
            self.assertEqual(body, public_server.ASK_PAGE if method == "GET" else b"")
        self.assertEqual(self.get_message(message_id)["status"], "approved")
        self.assertFalse(self.ctx.is_suppressed(self.get_lead(lead_id)["email"]))
        self.assertEqual(self.audit_count(), before)

    def test_button_blocks_the_person_and_cancels_waiting_emails(self):
        lead_id, message_id = self.approved_message()
        status, _, body = self.request("POST", f"/u/{self.token()}", "List-Unsubscribe=One-Click",
                                       {"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual((status, body), (200, public_server.DONE_PAGE))
        self.assertTrue(self.ctx.is_suppressed(self.get_lead(lead_id)["email"]))
        self.assertEqual(self.get_lead(lead_id)["status"], "opted_out")
        self.assertEqual(self.get_message(message_id)["status"], "cancelled")
        self.assertEqual(self.orch.sender.send_due()["sent"], 0)

    def test_one_click_needs_no_login_cookie_or_second_step(self):
        self.lead()
        boundary = "multipart/form-data; boundary=x"
        body = '--x\r\nContent-Disposition: form-data; name="List-Unsubscribe"\r\n\r\nOne-Click\r\n--x--\r\n'
        status, headers, _ = self.request("POST", f"/u/{self.token()}", body, {"Content-Type": boundary})
        self.assertEqual(status, 200)
        self.assertIsNone(headers["Set-Cookie"])
        self.assertIsNone(headers["Location"])
        self.assertEqual(self.get_lead()["status"], "opted_out")

    def test_empty_body_and_query_string_are_accepted(self):
        self.lead()
        self.assertEqual(self.request("POST", f"/u/{self.token()}?utm_source=x")[0], 200)
        self.assertEqual(self.get_lead()["status"], "opted_out")

    def test_twice_is_harmless(self):
        self.lead()
        answers = [self.request("POST", f"/u/{self.token()}")[::2] for _ in range(2)]
        self.assertEqual(answers[0], answers[1])
        self.assertEqual(self.ctx.db.scalar("SELECT COUNT(*) FROM suppression"), 1)
        self.assertIsNone(self.ctx.verify_audit_chain())

    def test_unknown_token_gets_the_same_answer_as_a_real_one(self):
        self.lead()
        for method in ("GET", "POST"):
            real, unknown = (self.request(method, f"/u/{t}") for t in (self.token(), UNKNOWN))
            self.assertEqual((real[0], real[2]), (unknown[0], unknown[2]))
        self.assertEqual(self.ctx.db.scalar("SELECT COUNT(*) FROM suppression"), 1)

    def test_malformed_tokens_never_get_a_false_confirmation(self):
        self.lead()
        token = self.token()
        for bad in ("", token[:-1], token + "/x", "A" * 5000, "%27%20OR%201=1--", "../" + token):
            for method in ("GET", "POST"):
                with self.subTest(bad=bad[:40], method=method):
                    status, _, body = self.request(method, "/u/" + bad)
                    self.assertEqual((status, body), (404, public_server.BAD_LINK_PAGE))
        self.assertEqual(self.get_lead()["status"], "new")

    def test_real_tokens_have_the_expected_format(self):
        """If the agents change how tokens are made, public_server.TOKEN must change too."""
        _, message_id = self.sent_message()
        self.assertRegex(self.token(), f"^{public_server.TOKEN.pattern}$")
        self.assertRegex(self.get_message(message_id)["open_token"], f"^{public_server.TOKEN.pattern}$")

    def test_failure_is_not_confirmed(self):
        self.lead()
        with mock.patch("outreach.integration.unsubscribe", side_effect=sqlite3.OperationalError("locked")):
            status, headers, body = self.request("POST", f"/u/{self.token()}")
        self.assertEqual((status, body), (503, public_server.RETRY_PAGE))
        self.assertTrue(headers["Retry-After"])
        self.assertIn("NOT saved", self.log.getvalue())
        self.assertNotIn(self.token(), self.log.getvalue())

    def test_missing_database_is_an_error_and_is_not_created(self):
        self.server.db_path = str(Path(self.tmp.name) / "gone.sqlite3")
        self.assertEqual(self.request("POST", f"/u/{UNKNOWN}")[0], 503)
        self.assertFalse(Path(self.server.db_path).exists())

    def test_removals_survive_a_restart(self):
        self.lead()
        self.request("POST", f"/u/{self.token()}")
        self.stop()
        self.start()
        self.assertEqual(self.request("GET", f"/u/{self.token()}")[0], 200)
        with contextlib.closing(DB(self.db_path)) as fresh:  # closed before tearDown: Windows locks open files
            self.assertEqual(fresh.scalar("SELECT COUNT(*) FROM suppression"), 1)


class OpenPixelTests(ServerCase):
    def test_open_is_recorded_once(self):
        _, message_id = self.sent_message()
        path = f"/o/{self.get_message(message_id)['open_token']}"
        status, headers, body = self.request("GET", path)
        self.assertEqual((status, headers["Content-Type"], body), (200, "image/gif", TRACKING_PIXEL))
        self.assertEqual(headers["Cache-Control"], "no-store")
        first = self.get_message(message_id)["opened_at"]
        self.assertIsNotNone(first)
        self.request("GET", path)
        self.assertEqual(self.get_message(message_id)["opened_at"], first)
        self.assertEqual(ReportingAgent(self.ctx).metrics()["opened"], 1)

    def test_head_and_invalid_codes_record_nothing(self):
        _, message_id = self.sent_message()
        token = self.get_message(message_id)["open_token"]
        self.assertEqual(self.request("HEAD", f"/o/{token}")[0], 200)
        for bad in ("", UNKNOWN, token[:-1], "A" * 5000):
            status, _, body = self.request("GET", f"/o/{bad}")
            self.assertEqual((status, body), (200, TRACKING_PIXEL))
        self.assertIsNone(self.get_message(message_id)["opened_at"])

    def test_database_failure_still_returns_the_image(self):
        with mock.patch("outreach.integration.open_pixel", side_effect=sqlite3.OperationalError("locked")):
            status, _, body = self.request("GET", f"/o/{UNKNOWN}")
        self.assertEqual((status, body), (200, TRACKING_PIXEL))
        self.assertIn("open not recorded", self.log.getvalue())


class ServerTests(ServerCase):
    def test_nothing_else_is_public(self):
        for path in ("/", "/u", "/o", "/review", "/webhooks/resend", "/t.sqlite3", "/U/" + UNKNOWN):
            for method in ("GET", "POST"):
                with self.subTest(path=path, method=method):
                    self.assertEqual(self.request(method, path)[0], 404)
        self.assertEqual(self.request("POST", f"/o/{UNKNOWN}")[0], 404)
        self.assertEqual(self.request("DELETE", f"/u/{UNKNOWN}")[0], 501)

    def test_bad_requests_change_nothing(self):
        self.lead()
        path = f"/u/{self.token()}"
        # Only the header is sent: the limit applies before the body is read.
        for header, expected in (("Content-Length: 10001", b"413"), ("Content-Length: -1", b"400"),
                                 ("Content-Length: x", b"400"), ("Transfer-Encoding: chunked", b"411")):
            with self.subTest(header=header):
                answer = self.raw(f"POST {path} HTTP/1.1\r\nHost: x\r\n{header}\r\n\r\n".encode())
                self.assertEqual(answer.split()[1], expected)
        self.assertIn(b" 400 ", self.raw(f"GET {path} extra HTTP/1.1\r\n\r\n".encode()).splitlines()[0])
        self.assertEqual(self.get_lead()["status"], "new")

    def test_silent_client_is_dropped(self):
        self.lead()
        with mock.patch.object(public_server.Handler, "timeout", 0.2):
            with socket.create_connection(("127.0.0.1", self.server.server_port), timeout=10) as sock:
                sock.sendall(f"POST /u/{self.token()} HTTP/1.1\r\nContent-Length: 50\r\n\r\n".encode())
                self.assertIn(b" 408 ", sock.recv(4096).splitlines()[0])

    def test_security_headers_and_no_version(self):
        for path in (f"/u/{UNKNOWN}", f"/o/{UNKNOWN}", "/nothing"):
            _, headers, _ = self.request("GET", path)
            for name, value in public_server.SECURITY_HEADERS.items():
                self.assertEqual(headers[name], value)
            self.assertNotIn("Python", headers["Server"])

    def test_logs_hold_no_tokens(self):
        _, message_id = self.sent_message()
        tokens = [self.token(), self.get_message(message_id)["open_token"]]
        self.request("GET", f"/u/{tokens[0]}")
        self.request("POST", f"/u/{tokens[0]}")
        self.request("GET", f"/o/{tokens[1]}")
        self.request("DELETE", f"/u/{tokens[0]}")
        self.raw(f"GET /u/{tokens[0]} extra HTTP/1.1\r\n\r\n".encode())
        log = self.log.getvalue()
        self.assertIn("POST /u/... 200", log)
        for token in tokens:
            self.assertNotIn(token, log)
        self.assertNotIn("127.0.0.1", log)

    def test_no_request_is_lost_while_the_campaign_writes(self):
        ids = [self.lead(f"p{i}@company{i}.example.test") for i in range(20)]
        tokens = [self.token(i) for i in ids]
        answers = []
        threads = [threading.Thread(target=lambda t=t: answers.append(self.request("POST", f"/u/{t}")[0]))
                   for t in tokens]
        with contextlib.closing(DB(self.db_path)) as campaign:  # closed before tearDown: Windows locks open files
            campaign.execute("BEGIN IMMEDIATE")  # the campaign holds the write lock
            for thread in threads:
                thread.start()
            time.sleep(1)
            self.assertEqual(answers, [])  # waiting, not refused
            campaign.execute("COMMIT")
        for thread in threads:
            thread.join()
        self.assertEqual(answers, [200] * 20)
        self.assertEqual(self.ctx.db.scalar("SELECT COUNT(*) FROM leads WHERE status='opted_out'"), 20)
        self.assertIsNone(self.ctx.verify_audit_chain())


class SetupTests(ServerCase):
    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = public_server.main(["--db", str(self.db_path), "--repo", str(REPO), *args])
        return code, out.getvalue()

    def test_settings_must_point_to_these_paths(self):
        good = {"unsubscribe_base_url": "https://a.example.test/u/", "open_tracking_base_url": "https://a.example.test/o/"}
        self.assertEqual(public_server.settings_problems(good), [])
        for bad in ("", "http://a.example.test/u/", "https://a.example.test/u", "https://a.example.test/out/u/",
                    "https://REPLACE.example/u/", "https://a.example.test/u/?t="):
            with self.subTest(bad=bad):
                self.assertEqual(len(public_server.settings_problems({**good, "unsubscribe_base_url": bad})), 1)

    def test_check_calls_the_public_addresses(self):
        base = f"http://127.0.0.1:{self.server.server_port}"
        before = self.audit_count()
        good = {"unsubscribe_base_url": f"{base}/u/", "open_tracking_base_url": f"{base}/o/"}
        self.assertEqual(public_server.public_problems(good), [])
        self.assertEqual(self.audit_count(), before)
        self.assertEqual(len(public_server.public_problems({**good, "unsubscribe_base_url": f"{base}/x/"})), 2)
        with mock.patch.object(public_server, "public_problems", return_value=[]):
            self.assertEqual(self.run_main("--check"), (0, "OK: the public links work\n"))
        with mock.patch.object(public_server, "public_problems", return_value=["down"]):
            self.assertEqual(self.run_main("--check"), (1, "FAIL down\n"))

    def test_refuses_a_wrong_database_or_repository(self):
        missing = Path(self.tmp.name) / "none.sqlite3"
        self.assertEqual(public_server.main(["--db", str(missing), "--repo", str(REPO)]), 2)
        self.assertFalse(missing.exists())
        empty = Path(self.tmp.name) / "empty.sqlite3"
        DB(empty).close()
        self.assertEqual(public_server.main(["--db", str(empty), "--repo", str(REPO)]), 2)
        self.assertEqual(public_server.main(["--db", str(self.db_path), "--repo", self.tmp.name]), 2)


class RehearsalTests(unittest.TestCase):
    def test_whole_campaign(self):
        with contextlib.redirect_stderr(io.StringIO()):
            results = rehearsal.run(say=lambda text: None)
        self.assertGreater(len(results), 8)
        self.assertEqual([text for text, passed in results if not passed], [])


if __name__ == "__main__":
    unittest.main()
