"""Email over SMTP: account links, alerts, and the email buyer channel."""

from __future__ import annotations

import dataclasses
import logging
import os
import smtplib
import ssl
from email.message import EmailMessage
from typing import Optional

log = logging.getLogger("precourier.mail")


@dataclasses.dataclass(frozen=True)
class Mailer:
    host: str
    sender: str
    port: int = 587
    user: str = ""
    password: str = dataclasses.field(default="", repr=False)

    def send(self, to: str, subject: str, text: str,
             sender_name: str = "") -> None:
        if any(c in to + subject + sender_name for c in "\r\n"):
            raise ValueError("line break in an email header")
        message = EmailMessage()
        message["From"] = ('"%s" <%s>' % (sender_name.replace('"', ""),
                                          self.sender)
                           if sender_name else self.sender)
        message["To"], message["Subject"] = to, subject
        message.set_content(text)
        context = ssl.create_default_context()
        if self.port == 465:
            server = smtplib.SMTP_SSL(self.host, self.port, timeout=10,
                                      context=context)
        else:
            server = smtplib.SMTP(self.host, self.port, timeout=10)
        with server:
            if self.port != 465:
                server.starttls(context=context)
            if self.user:
                server.login(self.user, self.password)
            server.send_message(message)


def quietly(mailer: Optional[Mailer], to: str, subject: str, text: str) -> None:
    """For background use: a mail server being down must not break a request."""
    if mailer is None:
        return
    try:
        mailer.send(to, subject, text)
    except Exception as exc:                      # noqa: BLE001
        log.error("email not sent: %s", type(exc).__name__)


def from_env() -> Optional[Mailer]:
    host = os.environ.get("SMTP_HOST", "")
    if not host:
        return None
    sender = os.environ.get("SMTP_FROM", "")
    if not sender:
        raise RuntimeError("SMTP_FROM is needed with SMTP_HOST")
    return Mailer(host, sender, int(os.environ.get("SMTP_PORT", "587")),
                  os.environ.get("SMTP_USER", ""),
                  os.environ.get("SMTP_PASSWORD", ""))
