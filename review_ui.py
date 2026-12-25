"""T6: loopback-only reviewer workspace.

python review_ui.py                         practice session on a disposable demo database
python review_ui.py --db campaign.sqlite3   review the drafts and replies of an existing campaign
It never sends email: approved drafts leave only with the "send" or "cycle" command.
"""

import argparse
import json
import secrets
import sqlite3
import sys
import time
import webbrowser
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
from http.cookies import SimpleCookie
from datetime import datetime, timedelta, timezone
from tempfile import TemporaryDirectory
from demo import (
    demo_settings,
    HallucinatingLLM,
    LeadCollectionAgent,
    Context,
    DB,
    FakeFetcher,
    DryRunMailer,
    Orchestrator,
    ReviewService,
    ListNotifier,
)
from outreach.review import ReviewError
from outreach.agents.learning import LearningAgent
from outreach.agents.reporting import ReportingAgent
from outreach.agents.sending import SendingAgent

UI = Path(__file__).parent / "ui"


def seed(path):
    # Use a past Monday inside the campaign's sending window.
    today = datetime.now(timezone.utc)
    clock = (today - timedelta(days=today.weekday() + 7)).replace(
        hour=18, minute=0, second=0, microsecond=0
    )
    c = Context(DB(path), llm=HallucinatingLLM(), clock=lambda: clock, notifier=ListNotifier())
    config = demo_settings()
    config.update(
        meeting_link="https://cal.demo.example.test/42works/intro",
        approved_claims=[
            {"id": "C1", "text": "Our team builds custom software for growing companies."}
        ],
    )
    c.save_settings(config, "Simulator", "Isolated review exercise")
    pages = {}
    collector = LeadCollectionAgent(c, domain_check=lambda domain: True)
    names = [
        "Juniper",
        "Birchline",
        "Everpine",
        "Polarway",
        "Northstar",
        "Atlas",
        "Seaport",
        "Daybreak",
        "Meadow",
    ]
    for i, name in enumerate(names):
        domain = name.lower() + ".example.test"
        product = ["fleet scheduling tools", "energy dashboards", "retail planning tools",
                   "route planning software", "energy monitoring tools", "inventory software",
                   "booking systems", "payroll software", "accounting tools"][i]
        pages["https://" + domain] = (
            f"<html><body><p>{name} develops {product} for mid-sized businesses across Canada.</p></body></html>"
        )
        collector.add_lead(
            "team@" + domain,
            "demo",
            first_name="Alex Sam Jean Kai Nora Ellis Luca Jamie Robin".split()[i],
            company=name,
            segment="west",
            timezone="America/Toronto",
        )
    engine = Orchestrator(c, FakeFetcher(pages), DryRunMailer())
    engine.research_new()
    engine.draft_researched()
    review = ReviewService(c)
    drafts = review.pending_drafts()
    if len(drafts) != len(names):
        raise RuntimeError("Demo fixtures did not pass the draft checks")
    review.approve_batch([d["id"] for d in drafts[:3]], "Simulator")
    engine.sender.send_due()
    for i, row in enumerate(
        c.db.all("SELECT provider_id FROM messages WHERE status='sent' ORDER BY id")
    ):
        engine.sender.ingest_event(row["provider_id"], "delivered")
        if i == 0:
            engine.sender.ingest_event(row["provider_id"], "opened")
    # Staged exception cases, exclusive to the disposable demo database.
    review.reject(
        drafts[-1]["id"], "Simulator", "Check the contact before retrying.", redraft=False
    )
    review.approve(drafts[-2]["id"], "Simulator")
    c.db.execute(
        "UPDATE messages SET status='sending', provider='dry-run', sent_at=? WHERE id=?",
        (c.now_iso(), drafts[-2]["id"]),
    )
    c.db.execute(
        "INSERT INTO replies(lead_id,from_email,body,received_at,intent,decided_by,needs_human) VALUES(1,?,?,?,'unclear','Simulator',1)",
        (
            drafts[0]["to"],
            "Could you check back in March? We are still reviewing our plans.",
            c.now_iso(),
        ),
    )
    LearningAgent(c)._propose(
        "guidance",
        "Ask about the prospect’s priorities before suggesting a call.",
        {"source": "Simulated reviewer feedback"},
        {"op": "add_guidance", "text": "Lead with a question about current priorities."},
    )
    c.db.close()


def context(path):
    # No decision on these screens needs a model.
    return Context(DB(path), notifier=ListNotifier())


def open_campaign(path):
    """Check an existing campaign database. A mistyped name must not create an empty one."""
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"no campaign database at {path}")
    # Read-only, so a wrong file is left exactly as it was.
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        ready = conn.execute("SELECT COUNT(*) FROM settings_versions").fetchone()[0]
    except sqlite3.Error as err:
        raise ValueError(f"{path} is not a campaign database: {err}") from err
    finally:
        conn.close()
    if not ready:
        raise ValueError(f"{path} has no campaign settings: run the init command first")
    return path


def snapshot(c):
    review = ReviewService(c)

    def rows(sql):
        return [dict(row) for row in c.db.all(sql)]

    return dict(
        drafts=review.pending_drafts(),
        replies=review.pending_replies(),
        proposals=rows("SELECT * FROM proposals WHERE status='pending'"),
        leads=rows("SELECT id,company,email FROM leads WHERE status='needs_manual'"),
        stuck=SendingAgent(c, DryRunMailer()).stuck(),
        metrics=ReportingAgent(c).metrics(),
        paused=c.settings.get("paused", False),
        version=c.settings_version,
        audit=rows(
            "SELECT ts,actor,action,entity,entity_id,details FROM audit_log ORDER BY id DESC LIMIT 100"
        ),
    )


def act(c, user, data, demo=True):
    op = data["op"]
    i = int(data.get("id", 0))
    value = data.get("value", "").strip()
    review = ReviewService(c)
    if not user.strip():
        raise ValueError("Sign in first")
    if op == "batch":
        ids = data.get("ids")
        if (
            not isinstance(ids, list)
            or not 2 <= len(ids) <= 100
            or any(type(n) is not int for n in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("Choose at least two different drafts.")
        with c.db.tx():
            review.approve_batch(ids, user)
    elif op == "approve":
        review.approve(i, user)
    elif op in ("reject", "edit"):
        if not value:
            raise ValueError("Enter text before continuing.")
        if op == "reject":
            review.reject(i, user, value)
        else:
            review.edit_and_approve(i, user, value)
    elif op == "reply":
        review.resolve_reply(i, user, value)
    elif op in ("accept", "decline"):
        LearningAgent(c).decide(i, user, op == "accept")
    elif op == "retry":
        review.requeue_lead(i, user)
    elif op == "resolve":
        sender = SendingAgent(c, DryRunMailer())
        if not any(row["id"] == i for row in sender.stuck()):
            raise ValueError("This item has already changed.")
        sender.resolve_stuck(
            i, user, value, "demo-confirmed-" + str(i) if demo and value == "sent" else None
        )
    elif op in ("pause", "resume"):
        if i != c.settings_version or not value:
            raise ValueError("Refresh and enter a reason.")
        c.save_settings(dict(c.settings, paused=op == "pause"), user, value)
    else:
        raise ValueError("Unknown decision")


class Handler(BaseHTTPRequestHandler):
    # Idle browser connections must not block other requests on the local server.
    timeout = 3

    def log_message(self, *args):
        pass

    def send(self, status, payload, kind="application/json", cookie=None):
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        if cookie is not None:
            self.send_header(
                "Set-Cookie", "review=" + cookie + "; HttpOnly; SameSite=Strict; Path=/"
            )
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.headers.get("Host") != self.server.host:
            return self.send(403, {})
        files = {
            "/": ("index.html", "text/html"),
            "/app.js": ("app.js", "text/javascript"),
            "/style.css": ("style.css", "text/css"),
        }
        if self.path not in files:
            return self.send(404, {})
        name, kind = files[self.path]
        raw = (UI / name).read_bytes()
        if name == "index.html" and not self.server.demo:
            raw = raw.replace(b'data-mode="demo"', b'data-mode="campaign"')
        self.send(200, raw, kind)

    def do_POST(self):
        server = self.server
        if (
            self.path != "/api"
            or self.headers.get("Host") != server.host
            or self.headers.get("Origin") != "http://" + server.host
            or self.headers.get_content_type() != "application/json"
        ):
            return self.send(403, {})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length < 16000:
                raise ValueError("Invalid request size")
            data = json.loads(self.rfile.read(length))
            op = data["op"]
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
            sid = cookies["review"].value if "review" in cookies else ""
            if op == "login":
                name = data["name"].strip()
                if (not name or len(name) > 48 or not isinstance(data.get("key"), str)
                    or not secrets.compare_digest(data["key"].encode(), server.key.encode())):
                    return self.send(401, {"error": "Use the access code shown in the terminal."})
                if getattr(server, "reviewer", name) != name:
                    return self.send(401, {"error": "This code is already assigned to a different reviewer."})
                server.reviewer = name
                sid = secrets.token_urlsafe(32)
                server.sessions[sid] = (name, time.monotonic() + 3600)
                return self.send(200, {}, cookie=sid)
            user, expiry = server.sessions.get(sid, ("", 0))
            if expiry < time.monotonic():
                return self.send(401, {"error": "Sign in to continue."})
            if op == "logout":
                del server.sessions[sid]
                return self.send(200, {}, cookie="")
            c = context(server.path)
            try:
                if op != "state":
                    act(c, user, data, server.demo)
                result = dict(snapshot(c), user=user)
            finally:
                c.db.close()
            self.send(200, result)
        except (ValueError, TypeError, AttributeError, KeyError, ReviewError) as err:
            self.send(400, {"error": str(err)})
        except sqlite3.Error:
            self.send(503, {"error": "The database is busy. Try again in a moment."})


def make_server(path, demo=True):
    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.path, server.demo = Path(path), demo
    server.sessions = {}
    server.key = secrets.token_urlsafe(9)
    server.host = "127.0.0.1:" + str(server.server_port)
    return server


def serve(path, demo, browser):
    with make_server(path, demo) as server:
        url = "http://" + server.host + "/"
        print(
            "42works | " + ("OFFLINE DEMO" if demo else f"CAMPAIGN {path}: decisions are real") + "\n"
            + url
            + "\nAccess code: "
            + server.key
            + "\nCtrl+C to stop" + (" and discard the session." if demo else "."),
            flush=True,
        )
        if browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def run(argv=None):
    parser = argparse.ArgumentParser(description="Review interface (T6)")
    parser.add_argument("--db", help="an existing campaign database; without it, a disposable demo is used")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    if args.db:
        try:
            path = open_campaign(args.db)
        except ValueError as err:
            print(f"error: {err}", file=sys.stderr)
            return 2
        serve(path, False, not args.no_browser)
        return 0
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "practice.sqlite3"
        seed(path)
        serve(path, True, not args.no_browser)
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
