"""Full rehearsal of T9: a simulated campaign and the real public server, over HTTP.

    python rehearsal.py

Two fictional people get the first email. Ana opens it and unsubscribes with the link in her
email; Rui does nothing. Four days later only Rui may get the follow-up. No real email is
sent, nothing leaves this computer, and the temporary database is deleted at the end.
"""
import argparse
import re
import sys
import tempfile
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import public_server

INBOX = "outreach@demo.example.test"
PEOPLE = {"Ana": "ana@acme.example.test", "Rui": "rui@globex.example.test"}


class CapturedSmtp:
    """Stands in for the IONOS server: keeps the finished emails instead of sending them."""

    def __init__(self):
        self.emails = []

    def __call__(self, host, port):
        return self

    def login(self, user, password):
        pass

    def send_message(self, message):
        self.emails.append(message)
        return {}

    def quit(self):
        pass


def call(url, data=None):
    with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=30) as response:
        return response.status, response.read()


def run(say=print):
    """Return a list of (check, passed)."""
    from demo import demo_settings
    from outreach.agents.lead_collection import LeadCollectionAgent
    from outreach.agents.reporting import ReportingAgent
    from outreach.context import Context
    from outreach.db import DB
    from outreach.llm import OfflineLLM
    from outreach.mailer import SmtpMailer
    from outreach.orchestrator import Orchestrator
    from outreach.review import ReviewService
    from outreach.web import FakeFetcher

    results = []

    def check(text, passed):
        results.append((text, bool(passed)))
        say(f"{'ok  ' if passed else 'FAIL'} {text}")

    # The last Monday that is over, at 10:00 or 11:00 in Toronto: inside the sending window.
    today = datetime.now(timezone.utc).replace(hour=15, minute=0, second=0, microsecond=0)
    clock = {"now": today - timedelta(days=today.weekday() + 7)}

    with tempfile.TemporaryDirectory() as folder:
        db_path = Path(folder) / "campaign.sqlite3"
        ctx = Context(DB(db_path), llm=OfflineLLM(), clock=lambda: clock["now"])
        server = None
        try:
            settings = demo_settings()
            settings.update({"unsubscribe_base_url": "https://outreach.example.test/u/",
                             "open_tracking_base_url": "https://outreach.example.test/o/"})
            ctx.save_settings(settings, "rehearsal", "setup")
            server = public_server.PublicServer(("127.0.0.1", 0), db_path)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            local = f"http://127.0.0.1:{server.server_port}"

            def localise(url):
                return url.replace("https://outreach.example.test", local)

            smtp = CapturedSmtp()
            mailer = SmtpMailer(host="smtp.example.test", port=465, passwords={INBOX: "x"}, smtp_factory=smtp)
            pages = {f"https://{email.split('@')[1]}":
                     f"<title>{name}</title><p>{email.split('@')[1].split('.')[0].title()} develops logistics "
                     "software for mid-sized businesses in Toronto since 2015.</p>"
                     for name, email in PEOPLE.items()}
            campaign = Orchestrator(ctx, FakeFetcher(pages), mailer)
            review = ReviewService(ctx)
            collector = LeadCollectionAgent(ctx, domain_check=lambda domain: True)
            for name, email in PEOPLE.items():
                collector.add_lead(email, "rehearsal", first_name=name,
                                   company=email.split("@")[1].split(".")[0].title())

            def approve_and_send():
                smtp.emails.clear()
                for draft in review.pending_drafts():
                    review.approve(draft["id"], "rehearsal")
                campaign.sender.send_due()
                return {m["To"]: m for m in smtp.emails}

            campaign.research_new()
            campaign.draft_researched()
            first = approve_and_send()
            check("both people get the first email", set(first) == set(PEOPLE.values()))

            email = first[PEOPLE["Ana"]]
            link = email["List-Unsubscribe"].strip("<>")
            html = email.get_body(("html",)).get_content()
            image = re.search(r'<img src="([^"]+)"', html).group(1)
            check("the link in the text is the one in the email headers",
                  link in email.get_body(("plain",)).get_content())

            call(localise(image))
            call(localise(image))
            opened = ctx.db.scalar("SELECT COUNT(*) FROM messages WHERE opened_at IS NOT NULL")
            check("opening the email twice counts as one open in the report",
                  opened == ReportingAgent(ctx).metrics()["opened"] == 1)

            status, body = call(localise(link))
            check("the link shows the page with the button", (status, body) == (200, public_server.ASK_PAGE))
            check("seeing the page does not remove Ana", not ctx.is_suppressed(PEOPLE["Ana"]))

            clock["now"] += timedelta(days=4)
            campaign.writer.schedule_followups()
            waiting = {d["id"] for d in review.pending_drafts()}
            check("both follow-ups are written", len(waiting) == 2)

            status, body = call(localise(link), b"List-Unsubscribe=One-Click")
            check("the button confirms the removal", (status, body) == (200, public_server.DONE_PAGE))
            check("Ana is on the suppression list", ctx.is_suppressed(PEOPLE["Ana"]))
            check("only Rui gets the follow-up", set(approve_and_send()) == {PEOPLE["Rui"]})
            report = ReportingAgent(ctx).metrics()
            check("the report shows one opt-out and no rule broken",
                  report["opt_outs"] == 1 and report["breaches"] == [])
            check("the audit log is intact", ctx.verify_audit_chain() is None)
        finally:
            if server:
                server.shutdown()
                server.server_close()
            ctx.db.close()
    return results


def main():
    parser = argparse.ArgumentParser(description="Rehearse T9 with simulated emails")
    parser.add_argument("--repo", help="folder of 42works-outreach-agents (default: this folder, or next to it)")
    args = parser.parse_args()
    try:
        public_server.load_outreach(args.repo)
    except public_server.SetupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    results = run()
    passed = sum(ok for _, ok in results)
    print(f"\n{passed} of {len(results)} checks passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
