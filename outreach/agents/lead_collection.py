"""Lead Collection Agent (T3): compiles prospect emails and company details."""
import csv
import io
import json
import re
import secrets
import socket
from html import unescape
from urllib.parse import unquote

from ..context import sha256, valid_timezone
from ..email_verification import VerificationError
from ..web import html_to_text

ACTOR = "lead_collection_agent"
EMAIL = re.compile(r"^[A-Za-z0-9._%+'-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})$")
_FIND_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
NEVER_CONTACT = re.compile(
    r"^(no-?reply|do-?not-?reply|postmaster|abuse|mailer-daemon|privacy|legal|dpo|gdpr|security|billing|careers|jobs)[@+.]",
    re.I)
# Mailboxes whose role has nothing to do with buying AI services. CASL implied consent for a
# published address requires the message to be relevant to the recipient's business role.
OFF_ROLE = re.compile(
    r"^(recruit(ing|ment)?|hr|hiring|talent|newsletters?|news|unsubscribe|support|customer-?(support|service|care)|"
    r"servicing|service|claims?|orders?|returns|sales|accounts-?(payable|receivable)|ap|ar|invoices?|"
    r"webmaster|press|media)[@+.]", re.I)
CONTACT_PAGES = ("", "/contact", "/contact-us", "/about", "/about-us", "/team")
# CASL s.10(9)(b): an address published with a statement refusing unsolicited commercial
# messages gives no implied consent. One such statement anywhere on the site skips the site.
NO_SOLICITATION = re.compile(
    r"(no|not accept|do not (send|want)|does not (accept|want)|not wish to receive)\s+(any\s+)?"
    r"((unsolicited|commercial|marketing|sales|promotional)\s+){1,3}(e-?mails?|messages?|solicitations?|offers?|calls?)"
    r"|\bno solicit(ing|ation|ations)?\b"
    r"|\bunsolicited\s+(\w+\s+){0,2}(e-?mails?|messages?|solicitations?|sales|offers?|calls?)\b"
    r"|\b(e-?mails?|courriels?|messages?|sollicitations?)\s+(\w+\s+)?non[- ]sollicit"
    r"|aucune sollicitation|pas de sollicitation|sollicitations? non sollicit|ne (pas|aucun).{0,30}sollicitation",
    re.I)
GENERIC_MAILBOX = re.compile(
    r"^(info|contact|hello|hi|office|admin|sales|team|support|help|enquiries|inquiries|general|mail|service|"
    r"marketing|media|press|accounts|reception|bonjour)$", re.I)
_PERSONAL = re.compile(r"^([a-z]{2,})[._-]([a-z]{2,})$")


_HIDDEN = re.compile(r"<(script|style|template)\b.*?</\1\s*>|<!--.*?-->", re.I | re.S)
_JSON_ESCAPE = re.compile(r"\\u00([0-9a-f]{2})", re.I)


def visible_text(html):
    """All the text a visitor sees. Unlike html_to_text it keeps the footer and menus, where
    companies usually put the notice refusing unsolicited messages."""
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", _HIDDEN.sub(" ", html))))


def read_rows(path):
    """Rows of a CSV with lower-case, trimmed headers.

    Accepts the ';' separator that Excel uses in Portuguese and French locales, and headers
    such as 'Website' or ' company'. Excel's plain "CSV" format is not UTF-8, so accented names
    are read as Windows-1252 when UTF-8 fails.
    """
    with open(path, "rb") as handle:
        raw = handle.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    header = text.splitlines()[0] if text else ""
    delimiter = ";" if header.count(";") > header.count(",") else ","
    for row in csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter):
        yield {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k is not None}


def normalise_domain(value):
    """'https://www.Acme.ca/contact' -> 'acme.ca'."""
    value = (value or "").strip().lower()
    value = re.split(r"[/?#:]", re.sub(r"^[a-z]+://", "", value), maxsplit=1)[0]
    return value.removeprefix("www.")


def name_from_address(email):
    """first.last@ gives a first and last name; role mailboxes (info@, sales@) give none."""
    local = email.split("@", 1)[0].lower()
    if GENERIC_MAILBOX.match(local):
        return "", ""
    match = _PERSONAL.match(local)
    if not match or GENERIC_MAILBOX.match(match.group(1)):
        return "", ""
    return match.group(1).capitalize(), match.group(2).capitalize()


def domain_resolves(domain):
    try:
        socket.getaddrinfo(domain, None)
        return True
    except (socket.gaierror, UnicodeError):
        return False


class LeadCollectionAgent:
    def __init__(self, ctx, fetcher=None, domain_check=domain_resolves, verifier=None):
        self.ctx = ctx
        self.fetcher = fetcher
        self.domain_check = domain_check
        self.verifier = verifier

    def _verify(self, email):
        if self.verifier is None:
            return None
        try:
            accepted, status = self.verifier.check(email)
        except VerificationError as exc:
            return f"mailbox verification unavailable: {exc}"
        return None if accepted else f"mailbox verification: {status}"

    def add_lead(self, email, source, first_name="", last_name="", title="", company="", segment="default",
                 timezone="", evidence=None):
        """Validate and store one lead. Returns the id, or None when it was refused."""
        email = (email or "").strip().lower()
        match = EMAIL.match(email)
        reason = None
        if not match:
            reason = "invalid email syntax"
        elif NEVER_CONTACT.match(email):
            reason = "non-contactable mailbox"
        elif OFF_ROLE.match(email):
            reason = "mailbox role not relevant to the offer"
        elif self.ctx.is_suppressed(email):
            reason = "suppressed"
        elif self.ctx.db.one("SELECT 1 FROM leads WHERE email=?", (email,)):
            reason = "duplicate"
        elif not self.domain_check(match.group(1)):
            reason = "domain does not resolve"
        else:
            reason = self._verify(email)
        if reason:
            self.ctx.audit(ACTOR, "lead_refused", "lead", email, {"reason": reason, "source": source})
            return None
        timezone = (timezone or "").strip()
        if timezone and not valid_timezone(timezone):
            self.ctx.audit(ACTOR, "timezone_ignored", "lead", email, {"timezone": timezone})
            timezone = ""
        with self.ctx.db.tx():
            cur = self.ctx.db.execute(
                "INSERT INTO leads(email, first_name, last_name, title, company, domain, segment, timezone,"
                " source, unsubscribe_token, booking_ref, created_at, source_evidence)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (email, first_name.strip(), last_name.strip(), title.strip(),
                 company.strip() or match.group(1), match.group(1), segment.strip() or "default",
                 timezone or None, source, secrets.token_urlsafe(24), secrets.token_urlsafe(9), self.ctx.now_iso(),
                 json.dumps(evidence, sort_keys=True) if evidence else None),
            )
            self.ctx.audit(ACTOR, "lead_added", "lead", cur.lastrowid, {"source": source})
        return cur.lastrowid

    def collect_csv(self, path):
        """Columns: email, first_name, last_name, title, company, segment, timezone (e.g. America/Vancouver)."""
        added = 0
        for row in read_rows(path):
            added += self.add_lead(
                row.get("email"), f"csv:{path}", row.get("first_name") or "", row.get("last_name") or "",
                row.get("title") or "", row.get("company") or "", row.get("segment") or "default",
                row.get("timezone") or "",
            ) is not None
        return added

    def collect_website(self, domain, segment="default", company="", timezone=""):
        """Find addresses a company publishes on its own site, on its own domain.

        Each lead keeps the page it was found on, the page's hash and the time, which is the
        record CASL asks for when relying on a conspicuously published business address.
        A site that says it does not want unsolicited commercial messages is skipped entirely.
        """
        if self.fetcher is None:
            raise ValueError("a fetcher is required")
        domain = normalise_domain(domain)
        pages = []
        for path in CONTACT_PAGES:
            url = f"https://{domain}{path}"
            html = self.fetcher.get(url)
            if html:
                pages.append((url, html, html_to_text(html)))
        refusal = next((url for url, html, _ in pages if NO_SOLICITATION.search(visible_text(html))), None)
        if refusal:
            self.ctx.audit(ACTOR, "site_skipped", "domain", domain, {"reason": "no-solicitation notice", "url": refusal})
            return 0
        added, found = 0, set()
        for url, html, text in pages:
            if not company:
                title = _TITLE.search(html)
                if title:
                    company = re.split(r"\s[|\-–—]\s", unescape(title.group(1)).strip())[0].strip()
            # mailto: links are often URL-encoded ("mailto:%20info@..."), and page data in scripts is
            # JSON-escaped ("\\u003einfo@..."): undo both, or the code becomes part of the address.
            source = _JSON_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), unquote(unescape(html)))
            for email in _FIND_EMAIL.findall(text + " " + source):
                email = email.lower().lstrip("%.-_+")
                if (email.endswith("@" + domain) or email.endswith("." + domain)) and email not in found:
                    found.add(email)
                    first, last = name_from_address(email)
                    evidence = {"url": url, "page_sha256": sha256(html), "fetched_at": self.ctx.now_iso(),
                                "basis": "conspicuously published business address"}
                    added += self.add_lead(email, url, first_name=first, last_name=last, company=company,
                                           segment=segment, timezone=timezone, evidence=evidence) is not None
        self.ctx.audit(ACTOR, "website_scanned", "domain", domain, {"found": len(found), "added": added})
        return added

    def collect_sites(self, path):
        """A CSV of company websites: website (or domain), company, segment, timezone.

        The team chooses the companies; this reads each one's own site for published addresses.
        'unreadable' counts rows with no website, so a wrong file never looks like an empty run.
        """
        summary = {"sites": 0, "added": 0, "skipped": 0, "unreadable": 0}
        seen = set()
        for row in read_rows(path):
            domain = normalise_domain(row.get("website") or row.get("domain") or row.get("site"))
            if not domain:
                summary["unreadable"] += any(row.values())
                continue
            if domain in seen:
                continue
            seen.add(domain)
            summary["sites"] += 1
            added = self.collect_website(domain, row.get("segment") or "default", row.get("company") or "",
                                         row.get("timezone") or "")
            summary["added"] += added
            summary["skipped"] += added == 0
        return summary
