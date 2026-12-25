"""Sending from the IONOS mailboxes (SMTP), our own open tracking, bounce reports and 42works content rules."""
import email
import json
import os
import smtplib
from email import policy
from unittest import mock

from test_agents import ROOT, Base
from test_inbox import FakeImap, mail

from outreach.agents.sending import SendingAgent
from outreach.cli import live_mailer
from outreach.context import SettingsError, validate_live
from outreach.guardrails import check_content
from outreach.inbox_reader import ImapReplyReader, bounced_message_id
from outreach.integration import TRACKING_PIXEL, open_pixel
from outreach.mailer import MailerError, ResendMailer, SmtpMailer

INBOX = "outreach@demo.example.test"
TRACK = "https://track.example.test/o/"


class FakeSmtp:
    """Just enough of smtplib.SMTP_SSL for the mailer."""

    def __init__(self, refuse=None, fail=None):
        self.sent, self.logins, self.closed = [], [], False
        self.refuse, self.fail = refuse or {}, fail

    def __call__(self, host, port):
        self.host, self.port = host, port
        return self

    def login(self, user, password):
        if self.fail:
            raise self.fail
        self.logins.append((user, password))

    def send_message(self, msg):
        self.sent.append(msg)
        return self.refuse

    def quit(self):
        self.closed = True


def smtp_mailer(fake, passwords=None):
    return SmtpMailer(host="smtp.example.test", port=465, passwords=passwords or {INBOX: "pw"},
                      smtp_factory=fake)


class SmtpMailerTests(Base):
    def send(self, mailer, **extra):
        return mailer.send("ana@acme.example.test", f"Demo Sender <{INBOX}>", "Hello", "Hi Ana,\n\nBody",
                           "https://u.example.test/u/tok", {"Message-ID": "<abc@demo.example.test>"}, "k", **extra)

    def test_signs_in_as_the_sending_mailbox_and_keeps_the_message_id(self):
        fake = FakeSmtp()
        provider_id = self.send(smtp_mailer(fake), tracking_url=TRACK + "t1")
        self.assertEqual(provider_id, "<abc@demo.example.test>")
        self.assertEqual(fake.logins, [(INBOX, "pw")])
        msg = fake.sent[0]
        self.assertEqual(msg["Message-ID"], "<abc@demo.example.test>")
        self.assertEqual(msg["List-Unsubscribe"], "<https://u.example.test/u/tok>")
        self.assertEqual(msg["List-Unsubscribe-Post"], "List-Unsubscribe=One-Click")
        self.assertIn("Body", msg.get_body(("plain",)).get_content())
        self.assertIn(TRACK + "t1", msg.get_body(("html",)).get_content())
        self.assertTrue(fake.closed)

    def test_no_pixel_without_tracking(self):
        fake = FakeSmtp()
        self.send(smtp_mailer(fake))
        self.assertNotIn("<img", fake.sent[0].get_body(("html",)).get_content())

    def test_missing_password_refused_and_errors_become_mailer_errors(self):
        with self.assertRaises(MailerError):
            self.send(smtp_mailer(FakeSmtp(), passwords={"other@demo.example.test": "pw"}))
        with self.assertRaises(MailerError):
            self.send(smtp_mailer(FakeSmtp(fail=smtplib.SMTPAuthenticationError(535, b"bad"))))
        with self.assertRaises(MailerError):
            self.send(smtp_mailer(FakeSmtp(refuse={"ana@acme.example.test": (550, b"no")})))

    def test_passwords_come_from_the_environment(self):
        with mock.patch.dict(os.environ, {"SMTP_PASSWORDS": json.dumps({INBOX: "pw"})}, clear=False):
            self.assertEqual(SmtpMailer().passwords, {INBOX: "pw"})
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(MailerError):
                SmtpMailer()

    def test_live_mailer_defaults_to_smtp(self):
        with mock.patch.dict(os.environ, {"SMTP_PASSWORD": "pw", "RESEND_API_KEY": "re_x"}, clear=True):
            self.assertIsInstance(live_mailer(), SmtpMailer)
            os.environ["OUTREACH_MAILER"] = "resend"
            self.assertIsInstance(live_mailer(), ResendMailer)
            os.environ["OUTREACH_MAILER"] = "pigeon"
            with self.assertRaises(SettingsError):
                live_mailer()


class TrackingTests(Base):
    def setUp(self):
        super().setUp()
        settings = self.ctx.settings
        settings["open_tracking_base_url"] = TRACK
        self.ctx.save_settings(settings, "rita", "test")
        self.fake = FakeSmtp()
        self.lead_id, self.message_id = self.approved_message()
        self.assertEqual(SendingAgent(self.ctx, smtp_mailer(self.fake)).send_one(self.message_id), "sent")
        self.message = self.get_message(self.message_id)

    def test_smtp_send_counts_as_delivered_and_carries_a_unique_pixel(self):
        self.assertIsNotNone(self.message["delivered_at"])
        self.assertTrue(self.message["open_token"])
        self.assertEqual(self.message["provider_id"], self.message["message_id_header"])
        html = self.fake.sent[0].get_body(("html",)).get_content()
        self.assertIn(TRACK + self.message["open_token"], html)

    def test_pixel_records_one_open(self):
        status, kind, body = open_pixel(self.ctx, self.message["open_token"])
        self.assertEqual((status, kind, body), (200, "image/gif", TRACKING_PIXEL))
        first = self.get_message(self.message_id)["opened_at"]
        self.assertIsNotNone(first)
        self.advance(1)
        open_pixel(self.ctx, self.message["open_token"])
        self.assertEqual(self.get_message(self.message_id)["opened_at"], first)

    def test_unknown_token_answers_the_same_and_changes_nothing(self):
        self.assertEqual(open_pixel(self.ctx, "nope")[0], 200)
        self.assertEqual(open_pixel(self.ctx, "")[0], 200)
        self.assertIsNone(self.get_message(self.message_id)["opened_at"])

    def bounce(self, status="5.1.1", action="failed", original=None):
        """A delivery status report (RFC 3464) as a receiving server would mail it back."""
        original = original or self.message["message_id_header"]
        raw = (
            "From: Mail Delivery System <mailer-daemon@ionos.example.test>\n"
            f"To: {INBOX}\n"
            "Subject: Undelivered Mail Returned to Sender\n"
            "Message-ID: <dsn-1@ionos.example.test>\n"
            "MIME-Version: 1.0\n"
            'Content-Type: multipart/report; report-type=delivery-status; boundary="b"\n\n'
            "--b\nContent-Type: text/plain\n\nYour message could not be delivered.\n"
            "--b\nContent-Type: message/delivery-status\n\n"
            "Reporting-MTA: dns; mx.example.test\n\n"
            f"Final-Recipient: rfc822; ana@acme.example.test\nAction: {action}\nStatus: {status}\n"
            "--b\nContent-Type: text/rfc822-headers\n\n"
            f"From: {INBOX}\nMessage-ID: {original}\n"
            "--b--\n")
        return email.message_from_string(raw, policy=policy.default)

    def poll(self, *messages):
        imap = FakeImap(messages)
        return ImapReplyReader(self.ctx, "imap.example.test", "u", "p", imap_factory=imap).poll()

    def test_permanent_bounce_report_suppresses_the_lead(self):
        self.assertEqual(bounced_message_id(self.bounce()), self.message["message_id_header"])
        self.assertEqual(self.poll(self.bounce())["bounced"], 1)
        message = self.get_message(self.message_id)
        self.assertIsNotNone(message["bounced_at"])
        self.assertIsNone(message["delivered_at"])
        self.assertEqual(self.get_lead(self.lead_id)["status"], "bounced")
        self.assertTrue(self.ctx.is_suppressed("ana@acme.example.test"))

    def test_temporary_failure_is_not_a_bounce(self):
        report = self.bounce(status="4.2.2", action="delayed")
        self.assertIsNone(bounced_message_id(report))
        self.assertEqual(self.poll(report)["skipped"], 1)
        self.assertIsNone(self.get_message(self.message_id)["bounced_at"])

    def test_report_for_someone_elses_email_is_skipped(self):
        self.assertEqual(self.poll(self.bounce(original="<not-ours@x.example.test>"))["skipped"], 1)
        self.assertEqual(self.get_lead(self.lead_id)["status"], "in_sequence")

    def test_ordinary_replies_still_reach_the_reply_handler(self):
        summary = self.poll(mail("Ana <ana@acme.example.test>", "Sure, let's talk.",
                                 self.message["message_id_header"]))
        self.assertEqual(summary["handled"], 1)


class ContentRuleTests(Base):
    """The list 42works sent: no guarantees, pricing, discounts, made-up clients or results."""

    def settings(self):
        example = json.loads((ROOT / "config" / "campaign.example.json").read_text(encoding="utf-8"))
        settings = self.ctx.settings
        settings["banned_phrases"] = example["banned_phrases"]
        return settings

    def test_pricing_discounts_and_guarantees_are_blocked(self):
        lead = self.get_lead(self.lead())
        settings = self.settings()
        for text in ("Our pricing starts low.", "Plans from $500 a month.", "Only 900 CAD.", "A 20% off deal.",
                     "We guarantee results.", "Money-back if unhappy.", "We promise a reply.",
                     "Ask for a quote.", "A special offer for you.", "Cheaper than agencies."):
            problems = check_content("Hello", f"Hi Ana,\n\n{text}\n-- \nfooter", lead, settings)
            self.assertTrue(any(p.startswith("banned content") for p in problems), text)

    def test_ordinary_wording_passes(self):
        lead = self.get_lead(self.lead())
        problems = check_content("Hello", "Hi Ana,\n\nWe build websites for growing companies.\n-- \nfooter",
                                 lead, self.settings())
        self.assertFalse(any(p.startswith("banned content") for p in problems))

    def test_suite_number_in_the_postal_address_is_not_a_claim(self):
        lead = self.get_lead(self.lead())
        settings = {**self.settings(), "physical_address": "#1200 - 1055 West Hastings St, Vancouver"}
        for text, blocked in (("We build websites.", False), ("We are the #1 agency.", True)):
            problems = check_content("Hello", f"Hi Ana,\n\n{text}\n-- \n{settings['physical_address']}", lead, settings)
            self.assertEqual(any(p.startswith("banned content") for p in problems), blocked, text)


class LiveChecks(Base):
    def live_settings(self, **values):
        settings = self.ctx.settings
        settings.update({"meeting_link": "https://calendar.google.com/calendar/appointments/x",
                         "unsubscribe_base_url": "https://u.example.test/u/"}, **values)
        return settings

    def test_tracking_must_be_https_and_booking_link_is_required(self):
        validate_live(self.live_settings(open_tracking_base_url=TRACK))
        with self.assertRaises(SettingsError):
            validate_live(self.live_settings(open_tracking_base_url="http://track.example.test/o/"))
        with self.assertRaises(SettingsError):
            validate_live(self.live_settings(meeting_link=""))

    def test_links_that_would_break_when_the_code_is_added_are_refused(self):
        for key in ("unsubscribe_base_url", "open_tracking_base_url"):
            with self.assertRaises(SettingsError):
                validate_live(self.live_settings(**{key: "https://u.example.test/u"}))


class StuckTests(Base):
    def test_resolving_as_sent_without_an_id_keeps_opens_and_bounces(self):
        _, message_id = self.approved_message()
        self.ctx.db.execute("UPDATE messages SET status='sending', provider='smtp', open_token='tok',"
                            " message_id_header='<m@demo.example.test>', sent_at=? WHERE id=?",
                            (self.ctx.now_iso(), message_id))
        self.orch.sender.resolve_stuck(message_id, "Tester", "sent")
        self.assertEqual(self.get_message(message_id)["provider_id"], "<m@demo.example.test>")
        self.assertTrue(self.orch.sender.record_open("tok"))


class LlmCheckTests(Base):
    def test_llm_check_reports_a_json_answer(self):
        import contextlib
        import io
        from pathlib import Path

        from outreach.cli import main
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["--db", str(Path(self.tmp.name) / "c.sqlite3"), "--offline", "llm-check"])
        self.assertEqual(code or 0, 0)
        self.assertTrue(json.loads(out.getvalue())["json_ok"])

    def test_provider_error_text_is_kept(self):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        from outreach.llm import LLMError, OpenAILLM

        class Refuse(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b'{"detail": "response_format is not supported by this model"}')

            def log_message(self, *a):
                pass

        server = HTTPServer(("127.0.0.1", 0), Refuse)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        llm = OpenAILLM(api_key="k", model="m", base_url=f"http://127.0.0.1:{server.server_port}", retries=1)
        with self.assertRaises(LLMError) as caught:
            llm.complete_json("t", "s", {})
        self.assertIn("response_format is not supported", str(caught.exception))


class MeetingClaimTests(Base):
    """Seen with NVIDIA NIM: 'happy to chat next week' came back as meeting_booked."""

    class Says:
        can_verify = True

        def __init__(self, intent):
            self.intent = intent

        def complete_json(self, task, system, payload):
            return {"intent": self.intent, "confidence": 0.95}

    def classify(self, text):
        from outreach.agents.reply_handler import ReplyAgent
        self.ctx.llm = self.Says("meeting_booked")
        return ReplyAgent(self.ctx).classify(text)

    def test_willingness_to_meet_is_not_a_booked_meeting(self):
        self.assertEqual(self.classify("Thanks for reaching out. Yes, happy to chat next week."),
                         ("interested", "llm+rule"))

    def test_confirmed_meeting_stays_booked(self):
        self.assertEqual(self.classify("I booked Tuesday at 10 through your link, see you then."),
                         ("meeting_booked", "llm"))
        self.assertEqual(self.classify("Reunião marcada para quinta."), ("meeting_booked", "llm"))


class TrialModelTests(Base):
    def test_free_nvidia_trial_is_refused_for_live_sends(self):
        from outreach.cli import check_live_model
        nim = {"OPENAI_BASE_URL": "https://integrate.api.nvidia.com/v1"}
        with mock.patch.dict(os.environ, nim, clear=True):
            with self.assertRaises(SettingsError):
                check_live_model()
        with mock.patch.dict(os.environ, {**nim, "LLM_PRODUCTION_TERMS": "confirmed"}, clear=True):
            check_live_model()
        with mock.patch.dict(os.environ, {}, clear=True):
            check_live_model()

    def test_real_replies_never_reach_the_trial_model(self):
        import contextlib
        import io
        from pathlib import Path

        from outreach import cli
        seen = []

        class Reader:
            def __init__(self, ctx, *args, **kwargs):
                seen.append(ctx.llm)

            def poll(self):
                return {}

        args = ["--db", str(Path(self.tmp.name) / "p.sqlite3"), "poll-inbox", "--host", "h", "--user", "u"]
        nim = {"OPENAI_BASE_URL": "https://integrate.api.nvidia.com/v1", "OPENAI_API_KEY": "k"}
        for extra in ({}, {"LLM_PRODUCTION_TERMS": "confirmed"}):
            err = io.StringIO()
            with mock.patch.dict(os.environ, {**nim, **extra}), mock.patch.object(cli, "ImapReplyReader", Reader), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                self.assertEqual(cli.main(args) or 0, 0)
            self.assertEqual("NVIDIA trial key" in err.getvalue(), not extra)
        self.assertIsNone(seen[0])
        self.assertIsNotNone(seen[1])

    def test_without_a_model_opt_outs_still_work_and_the_rest_waits_for_a_person(self):
        from outreach.agents.reply_handler import ReplyAgent
        self.ctx.llm = None
        agent = ReplyAgent(self.ctx)
        self.assertEqual(agent.classify("Please unsubscribe me")[0], "opt_out")
        self.assertEqual(agent.classify("Yes, happy to chat")[0], "opt_out_pending")
