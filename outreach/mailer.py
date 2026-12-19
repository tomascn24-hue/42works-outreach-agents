"""Email delivery back ends. Dry-run is the default; real sends need an explicit opt-in."""
import html
import http.client
import json
import os
import re
import smtplib
import ssl
import urllib.request
import uuid
from email.message import EmailMessage
from email.utils import formatdate, parseaddr


class MailerError(RuntimeError):
    pass


def to_html(body, tracking_url=None):
    """Plain layout with clickable links. Open tracking needs an HTML part to carry its pixel."""
    escaped = html.escape(body)
    linked = re.sub(r"https?://[^\s<]+", lambda m: f'<a href="{m.group(0)}">{m.group(0)}</a>', escaped)
    page = "<p>" + linked.replace("\n\n", "</p><p>").replace("\n", "<br>") + "</p>"
    if tracking_url:
        page += f'<img src="{html.escape(tracking_url)}" width="1" height="1" alt="" style="display:none">'
    return page


class DryRunMailer:
    """Sends nothing. Reports mark campaigns using it as simulated."""

    name = "dry-run"
    marks_delivered = False

    def __init__(self):
        self.outbox = []

    def send(self, to, from_addr, subject, body, unsubscribe_url, headers=None, idempotency_key=None,
             tracking_url=None):
        provider_id = "dry-" + uuid.uuid4().hex
        self.outbox.append({"to": to, "from": from_addr, "subject": subject, "body": body, "id": provider_id,
                            "headers": dict(headers or {}), "idempotency_key": idempotency_key,
                            "html": to_html(body, tracking_url)})
        return provider_id


class SmtpMailer:
    """Sends through the sending mailboxes themselves (IONOS), as 42works asked.

    The mailbox signs in with its own address. Passwords come from SMTP_PASSWORDS, a JSON object
    {"address": "password"}, or SMTP_PASSWORD when there is only one mailbox. There are no
    delivery or open webhooks: a message the server accepts counts as delivered, bounces are read
    from the mailbox by the inbox reader, and opens come from our own tracking pixel.
    The provider id is the Message-ID header, which bounce reports quote back.
    """

    name = "smtp"
    marks_delivered = True

    def __init__(self, host=None, port=None, passwords=None, timeout=30, smtp_factory=None):
        self.host = host or os.environ.get("SMTP_HOST", "smtp.ionos.com")
        self.port = int(port or os.environ.get("SMTP_PORT", "465"))
        if passwords is None:
            raw = os.environ.get("SMTP_PASSWORDS")
            try:
                passwords = json.loads(raw) if raw else {}
            except json.JSONDecodeError as exc:
                raise MailerError("SMTP_PASSWORDS must be a JSON object") from exc
        self.passwords = {k.lower(): v for k, v in passwords.items()}
        self.default_password = os.environ.get("SMTP_PASSWORD")
        if not self.passwords and not self.default_password:
            raise MailerError("SMTP_PASSWORDS or SMTP_PASSWORD is not set")
        self.timeout = timeout
        self.smtp_factory = smtp_factory

    def _connect(self):
        if self.smtp_factory:
            return self.smtp_factory(self.host, self.port)
        context = ssl.create_default_context()
        if self.port == 465:
            return smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout, context=context)
        conn = smtplib.SMTP(self.host, self.port, timeout=self.timeout)
        conn.starttls(context=context)
        return conn

    def send(self, to, from_addr, subject, body, unsubscribe_url, headers=None, idempotency_key=None,
             tracking_url=None):
        address = parseaddr(from_addr)[1].lower()
        password = self.passwords.get(address, self.default_password)
        if not password:
            raise MailerError(f"no SMTP password for {address}")
        headers = dict(headers or {})
        message_id = headers.pop("Message-ID", None) or f"<{uuid.uuid4().hex}@{address.rsplit('@', 1)[1]}>"
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = from_addr, to, subject
        msg["Date"], msg["Message-ID"] = formatdate(localtime=False), message_id
        msg["List-Unsubscribe"] = f"<{unsubscribe_url}>"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
        for key, value in headers.items():
            msg[key] = value
        msg.set_content(body)
        msg.add_alternative(to_html(body, tracking_url), subtype="html")
        try:
            conn = self._connect()
            try:
                conn.login(address, password)
                refused = conn.send_message(msg)
            finally:
                try:
                    conn.quit()
                except (smtplib.SMTPException, OSError):
                    pass
        except (smtplib.SMTPException, OSError) as exc:
            raise MailerError(str(exc)) from exc
        if refused:
            raise MailerError(f"recipient refused: {refused}")
        return message_id


class ResendMailer:
    name = "resend"
    marks_delivered = False

    def __init__(self, api_key=None, timeout=30, base_url="https://api.resend.com"):
        self.api_key = api_key or os.environ.get("RESEND_API_KEY")
        if not self.api_key:
            raise MailerError("RESEND_API_KEY is not set")
        self.timeout = timeout
        self.base_url = base_url

    def send(self, to, from_addr, subject, body, unsubscribe_url, headers=None, idempotency_key=None,
             tracking_url=None):
        payload = {
            "from": from_addr,
            "to": [to],
            "subject": subject,
            "text": body,
            "html": to_html(body, tracking_url),
            "headers": {
                **(headers or {}),
                "List-Unsubscribe": f"<{unsubscribe_url}>",
                "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
            },
        }
        request_headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        if idempotency_key:
            request_headers["Idempotency-Key"] = idempotency_key
        request = urllib.request.Request(
            self.base_url + "/emails", data=json.dumps(payload).encode("utf-8"), headers=request_headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))["id"]
        except (OSError, http.client.HTTPException, KeyError, json.JSONDecodeError) as exc:
            raise MailerError(str(exc)) from exc
