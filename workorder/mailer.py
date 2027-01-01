"""メールの送信（SMTP）。"""
from __future__ import annotations

import asyncio
import os
import re
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formatdate, parseaddr

# 宛先は 1 件だけ。区切り・空白・制御文字を含むものは、別の宛先やヘッダーになりうるので受け付けない
_ADDRESS = re.compile(r"[^\s,;:<>()\[\]\\\"@\x00-\x1f\x7f]+@[^\s,;:<>()\[\]\\\"@\x00-\x1f\x7f]+")
_SECURITY = ("starttls", "tls", "none")


class MailError(Exception):
    """送れなかった。`permanent` なら、送り直しても直らない。例外の文には宛先を入れない。"""

    def __init__(self, reason: str, permanent: bool) -> None:
        super().__init__(reason)
        self.reason, self.permanent = reason, permanent


@dataclass(frozen=True)
class Mailer:
    host: str
    port: int
    sender: str
    security: str = "starttls"
    username: str = ""
    password: str = field(default="", repr=False)
    timeout: float = 20.0

    @classmethod
    def from_env(cls) -> Mailer | None:
        host = os.getenv("SMTP_HOST", "")
        if not host:
            return None
        sender, security = os.getenv("MAIL_FROM", ""), os.getenv("SMTP_SECURITY") or "starttls"
        if not _ADDRESS.fullmatch(parseaddr(sender)[1]):
            raise RuntimeError("SMTP_HOST needs MAIL_FROM: the sender address")
        if security not in _SECURITY:
            raise RuntimeError(f"SMTP_SECURITY must be one of {', '.join(_SECURITY)}")
        username, password = os.getenv("SMTP_USERNAME", ""), os.getenv("SMTP_PASSWORD", "")
        if bool(username) != bool(password):
            raise RuntimeError("SMTP_USERNAME and SMTP_PASSWORD must be set together")
        if username and security == "none":
            raise RuntimeError("SMTP_USERNAME needs SMTP_SECURITY=starttls or tls: the password must not go in clear")
        port = int(os.getenv("SMTP_PORT") or (465 if security == "tls" else 587))
        return cls(host, port, sender, security, username, password)

    async def send(self, to: str, subject: str, body: str, message_id: str) -> None:
        if not to.isascii() or not _ADDRESS.fullmatch(to):
            raise MailError("invalid_email", permanent=True)
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.sender, to, subject
        msg["Date"] = formatdate()
        msg["Message-ID"] = f"<{message_id}@{parseaddr(self.sender)[1].rpartition('@')[2]}>"
        msg["Auto-Submitted"] = "auto-generated"
        msg.set_content(body)
        try:
            await asyncio.to_thread(self._send, msg, to)
        except smtplib.SMTPRecipientsRefused as exc:
            codes = [code for code, _ in exc.recipients.values()]
            raise MailError("recipient_refused", permanent=all(c >= 500 for c in codes)) from None
        except smtplib.SMTPAuthenticationError:
            raise MailError("smtp_auth", permanent=False) from None
        except smtplib.SMTPDataError as exc:  # メールそのものの拒否
            raise MailError("smtp_rejected", permanent=exc.smtp_code >= 500) from None
        except smtplib.SMTPResponseException:  # 差出人や接続の拒否。こちらの設定を直せば送れる
            raise MailError("smtp_rejected", permanent=False) from None
        except (OSError, smtplib.SMTPException):
            raise MailError("smtp_unavailable", permanent=False) from None

    def _send(self, msg: EmailMessage, to: str) -> None:
        tls = ssl.create_default_context()
        if self.security == "tls":
            smtp = smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout, context=tls)
        else:
            smtp = smtplib.SMTP(self.host, self.port, timeout=self.timeout)
        try:
            if self.security == "starttls":
                smtp.starttls(context=tls)
            if self.username:
                smtp.login(self.username, self.password)
            smtp.send_message(msg, to_addrs=[to])
            try:
                smtp.quit()
            except (OSError, smtplib.SMTPException):
                pass  # もう受け付けられている。失敗にすると同じメールをまた送ってしまう
        finally:
            smtp.close()
