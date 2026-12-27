"""Отправка писем сайта (сброс пароля, подтверждение почты). Без SMTP письма пишутся в data_dir/mail_outbox.log."""
from __future__ import annotations

import datetime as dt
import logging
import smtplib
import threading
from email.message import EmailMessage

logger = logging.getLogger("server.mail")


class Mailer:
    def __init__(self, st):
        self.st = st
        self.outbox: list[tuple[str, str, str]] = []
        self.last_error: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.st.smtp_host and self.st.mail_from)

    def _record_error(self, target: str, exc: Exception) -> None:
        msg = f"{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')} [email] {target}: {type(exc).__name__}: {exc}"
        self.last_error = f"{type(exc).__name__}: {exc}"
        logger.warning("Server mail failed: %s", msg)
        try:
            with open(self.st.data_dir / "mail_errors.log", "a", encoding="utf-8") as f:
                f.write(msg + "\n")
        except OSError:
            pass

    def _log_local(self, to: str, subject: str, body: str) -> None:
        ts = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        logger.info("SMTP не настроен — письмо сохранено локально: to=%s subject=%s", to, subject)
        entry = f"--- {ts} ---\nTo: {to}\nSubject: {subject}\n\n{body}\n\n"
        try:
            self.st.data_dir.mkdir(parents=True, exist_ok=True)
            with open(self.st.data_dir / "mail_outbox.log", "a", encoding="utf-8") as f:
                f.write(entry)
        except OSError:
            pass

    def send(self, to: str, subject: str, body: str, sync: bool = False) -> bool:
        if not to:
            self.last_error = "не указан адрес получателя"
            return False
        if self.st.mail_inline:
            self.last_error = ""
            self.outbox.append((to, subject, body))
            return True
        if not self.configured:
            self.last_error = "почта не настроена"
            self._log_local(to, subject, body)
            return False
        self.last_error = ""
        if sync:
            return self._send_smtp(to, subject, body)
        threading.Thread(target=self._send_smtp, args=(to, subject, body), daemon=True, name="server-mail").start()
        return True

    def _send_smtp(self, to: str, subject: str, body: str) -> bool:
        try:
            m = EmailMessage()
            m["From"], m["To"], m["Subject"] = self.st.mail_from, to, subject
            m.set_content(body)
            cls = smtplib.SMTP_SSL if self.st.smtp_port == 465 else smtplib.SMTP
            with cls(self.st.smtp_host, self.st.smtp_port, timeout=20) as s:
                if cls is smtplib.SMTP:
                    s.starttls()
                if self.st.smtp_user:
                    s.login(self.st.smtp_user, self.st.smtp_password)
                s.send_message(m)
            return True
        except Exception as e:  # noqa: BLE001
            self._record_error(to, e)
            return False
