"""Public endpoints for the 42works outreach campaign (T9).

    GET  /u/<token>   page with an unsubscribe button; changes nothing
    POST /u/<token>   unsubscribes (the button, or the mail client's one-click request)
    GET  /o/<token>   1x1 open-tracking image

Everything else is 404. The work is done by outreach/integration.py, which is not modified.
Standard library only. Run it on the machine that runs the campaign, on the same database
file, behind a proxy that provides HTTPS (see deploy/).

    python public_server.py --db campaign.sqlite3
    python public_server.py --db campaign.sqlite3 --check
"""
import argparse
import os
import re
import sys
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
REPO_NAME = "42works-outreach-agents"
MAX_BODY = 10_000
# Both kinds of token made by the agents have 32 characters: secrets.token_urlsafe(24) for
# leads and uuid4().hex for opens. A link cut short by a mail client therefore gets an honest
# "incomplete link" page instead of a false confirmation. The tests fail if the format changes.
TOKEN = re.compile(r"[A-Za-z0-9_-]{32}")

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                               "base-uri 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Robots-Tag": "noindex, nofollow",
}

PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
body {{ margin: 0; background: #f4f5f7; color: #1c2430; font: 17px/1.5 system-ui, sans-serif; }}
main {{ max-width: 26rem; margin: 12vh auto 0; padding: 2rem 1.5rem; background: #fff; border-radius: 10px; }}
h1 {{ margin: 0 0 .75rem; font-size: 1.4rem; line-height: 1.3; }}
p {{ margin: 0 0 1.25rem; }}
main > :last-child {{ margin-bottom: 0; }}
button {{ width: 100%; padding: .85rem; border: 0; border-radius: 8px; background: #1c4fd6; color: #fff;
  font: inherit; font-weight: 600; cursor: pointer; }}
button:hover {{ background: #163fae; }}
button:focus-visible {{ outline: 3px solid #1c2430; outline-offset: 2px; }}
</style>
</head>
<body><main><h1>{title}</h1>{content}</main></body>
</html>
"""


def page(title, content):
    return PAGE.format(title=title, content=content).encode("utf-8")


# The form has no action, so it posts to the page's own address and the token is never echoed.
ASK_PAGE = page("Unsubscribe from 42works emails?",
                "<p>Press the button and we will not email you again.</p>"
                '<form method="post"><input type="hidden" name="List-Unsubscribe" value="One-Click">'
                "<button type=\"submit\">Unsubscribe</button></form>")
DONE_PAGE = page("You have been unsubscribed",
                 "<p>You do not need to do anything else. If you still get an email from us, "
                 "reply to it with the word “unsubscribe”.</p>")
BAD_LINK_PAGE = page("This link is incomplete",
                     "<p>Open the link from the email again. You can also reply to the email with the word "
                     "“unsubscribe” and we will remove you.</p>")
RETRY_PAGE = page("We could not unsubscribe you just now",
                  "<p>Please try again in a few minutes. You can also reply to the email with the word "
                  "“unsubscribe” and we will remove you.</p>")
NOT_FOUND_PAGE = page("Page not found", "<p>There is nothing at this address.</p>")
ERROR_PAGE = page("The request could not be processed", "<p>Please go back and try again.</p>")


class SetupError(RuntimeError):
    pass


def load_outreach(repo=None):
    """Make the agents' package importable from wherever the repository was cloned."""
    choices = [repo] if repo else [os.environ.get("OUTREACH_REPO"), HERE, HERE.parent / REPO_NAME]
    for choice in filter(None, choices):
        root = Path(choice).resolve()
        if (root / "outreach" / "integration.py").is_file():
            if str(root) not in sys.path:
                sys.path.insert(0, str(root))
            from outreach import integration
            if not hasattr(integration, "open_pixel"):
                raise SetupError(f"{root} has no open_pixel: switch it to the branch ionos-nim-leads")
            return root
    raise SetupError(f"{REPO_NAME} not found: pass --repo with the folder where it was cloned")


@contextmanager
def open_context(db_path):
    """One connection per request. Never creates a database: an empty one would lose opt-outs."""
    from outreach.context import Context
    from outreach.db import DB
    if not Path(db_path).is_file():
        raise SetupError(f"database not found: {db_path}")
    ctx = Context(DB(db_path))
    try:
        if ctx.settings_version is None:
            raise SetupError(f"no campaign in {db_path}: run 'python -m outreach --db ... init' first")
        yield ctx
    finally:
        ctx.db.close()


class Handler(BaseHTTPRequestHandler):
    server_version = "42works"
    sys_version = ""
    timeout = 15  # seconds a client may stay silent before the connection is dropped
    head_only = False

    def do_GET(self):
        kind, token = self._route()
        if kind == "u":
            self._page(200, ASK_PAGE) if token else self._page(404, BAD_LINK_PAGE)
        elif kind == "o":
            self._pixel(token)
        else:
            self._page(404, NOT_FOUND_PAGE)

    def do_HEAD(self):
        self.head_only = True
        self.do_GET()

    def do_POST(self):
        kind, token = self._route()
        if not self._discard_body():
            return
        if kind != "u":
            self._page(404, NOT_FOUND_PAGE)
        elif not token:
            self._page(404, BAD_LINK_PAGE)
        else:
            self._unsubscribe(token)

    # ----- the two endpoints -----
    def _unsubscribe(self, token):
        from outreach import integration
        try:
            with open_context(self.server.db_path) as ctx:
                status = integration.unsubscribe(ctx, token)
        except Exception as exc:  # noqa: BLE001  never confirm an opt-out that was not saved
            self._problem("unsubscribe NOT saved", exc)
            self._page(503, RETRY_PAGE, {"Retry-After": "120"})
            return
        self._page(status, DONE_PAGE)

    def _pixel(self, token):
        from outreach import integration
        status, content_type, body = 200, "image/gif", integration.TRACKING_PIXEL
        if token and not self.head_only:
            try:
                with open_context(self.server.db_path) as ctx:
                    status, content_type, body = integration.open_pixel(ctx, token)
            except Exception as exc:  # noqa: BLE001  a lost open must not show as a broken image
                self._problem("open not recorded", exc)
        self._reply(status, content_type, body)

    # ----- request and response -----
    def _route(self):
        """('u' or 'o', token), with token None when malformed; (None, None) for any other path."""
        path = self.path.split("?", 1)[0]
        kind = {"/u/": "u", "/o/": "o"}.get(path[:3])
        token = path[3:]
        return kind, token if kind and TOKEN.fullmatch(token) else None

    def _discard_body(self):
        """The address alone says who to remove, so the body is read, within a limit, and ignored."""
        length = self.headers.get("Content-Length", "0")
        if self.headers.get("Transfer-Encoding"):
            self._page(411, ERROR_PAGE)
        elif not re.fullmatch(r"[0-9]{1,18}", length):
            self._page(400, ERROR_PAGE)
        elif int(length) > MAX_BODY:
            self._page(413, ERROR_PAGE)
        else:
            try:
                self.rfile.read(int(length))
                return True
            except TimeoutError:
                self._page(408, ERROR_PAGE)
        return False

    def _page(self, status, body, headers=None):
        self._reply(status, "text/html; charset=utf-8", body, headers)

    def _reply(self, status, content_type, body, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in {**SECURITY_HEADERS, **(headers or {})}.items():
            self.send_header(name, value)
        self.end_headers()
        if not self.head_only:
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        """Errors found by the standard library (bad request line, unknown method...)."""
        self.close_connection = True
        self._page(int(code), ERROR_PAGE)

    # ----- logs: never the token or the address of the visitor -----
    def log_request(self, code="-", size="-"):
        path = getattr(self, "path", "")
        route = path[:3] + "..." if path[:3] in ("/u/", "/o/") else "other"
        self._log(f"{self.command or '-'} {route} {int(code)}")

    def log_message(self, format, *args):
        """Called by the standard library with raw request data, so it is not written."""

    def _problem(self, what, exc):
        self._log(f"ERROR {what}: {type(exc).__name__}: {exc}")

    def _log(self, text):
        print(self.log_date_time_string(), text, file=sys.stderr, flush=True)


class PublicServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, address, db_path):
        self.db_path = str(db_path)
        super().__init__(address, Handler)

    def handle_error(self, request, client_address):
        """Usually a client that hung up. The default prints a traceback with its address."""
        print(f"connection dropped: {sys.exc_info()[0].__name__}", file=sys.stderr, flush=True)


def settings_problems(settings):
    """Reasons why the links in the emails would not reach this server."""
    problems = []
    for key, path in (("unsubscribe_base_url", "/u/"), ("open_tracking_base_url", "/o/")):
        url = settings.get(key) or ""
        parts = urlsplit(url)
        if not url:
            problems.append(f"{key} is empty")
        elif parts.scheme != "https" or not parts.netloc or "REPLACE" in url:
            problems.append(f"{key} is not a real https address: {url}")
        elif parts.path != path or parts.query or parts.fragment:
            problems.append(f"{key} must end in {path} right after the domain: {url}")
    return problems


def public_problems(settings):
    """Call the public addresses with a made-up token, which changes nothing."""
    from outreach.integration import TRACKING_PIXEL
    fake = "check-" + "0" * 26
    problems = []
    for name, url, data, expected in (
            ("unsubscribe page", settings["unsubscribe_base_url"], None, ASK_PAGE),
            ("unsubscribe button", settings["unsubscribe_base_url"], b"List-Unsubscribe=One-Click", DONE_PAGE),
            ("open image", settings["open_tracking_base_url"], None, TRACKING_PIXEL)):
        try:
            with urllib.request.urlopen(urllib.request.Request(url + fake, data=data), timeout=20) as response:
                if response.read() != expected:
                    problems.append(f"{name}: {url} answers, but not with this server's page")
        except OSError as exc:
            problems.append(f"{name}: {url} failed ({exc})")
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description="Public unsubscribe page and open-tracking image")
    parser.add_argument("--db", required=True, help="the campaign's database file")
    parser.add_argument("--repo", help=f"folder of {REPO_NAME} (default: this folder, or next to it)")
    parser.add_argument("--host", default="127.0.0.1", help="keep the default when a proxy provides HTTPS")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--check", action="store_true",
                        help="test the public addresses in the campaign settings, then exit")
    args = parser.parse_args(argv)
    try:
        load_outreach(args.repo)
        with open_context(args.db) as ctx:
            settings = ctx.settings
    except SetupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    problems = settings_problems(settings)
    if args.check:
        problems = problems or public_problems(settings)
        print("\n".join(f"FAIL {p}" for p in problems) or "OK: the public links work")
        return 1 if problems else 0
    for problem in problems:  # still start: links in emails already sent must keep working
        print(f"warning: {problem}", file=sys.stderr)
    with PublicServer((args.host, args.port), Path(args.db).resolve()) as server:
        print(f"listening on http://{args.host}:{server.server_port}", file=sys.stderr, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
