"""Уведомления: Telegram (команде) и почта (клиенту). Без настроек - ничего не отправляется; ошибки логируются и не ломают обработку."""
from __future__ import annotations
import datetime as dt
import logging
import smtplib
import threading
from email.message import EmailMessage

logger = logging.getLogger("crm.notify")


class Notifier:
    def __init__(self, st):
        self.st = st
        self.outbox: list[tuple] = []            # тесты (send_inline): что было бы отправлено
        self.last_error: str = ""

    def _record_error(self, channel: str, target: str, exc: Exception) -> None:
        msg = f"{dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')} [{channel}] {target}: {type(exc).__name__}: {exc}"
        self.last_error = f"{type(exc).__name__}: {exc}"
        logger.warning("CRM notify failed: %s", msg)
        try:
            log_path = self.st.data_dir / "notify.log"
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(msg + "\n")
        except OSError:
            pass

    def telegram(self, text: str, sync: bool = False) -> bool:
        if self.st.send_inline:
            self.last_error = ""
            self.outbox.append(("tg", text))
            return True
        if not (self.st.tg_token and self.st.tg_chat):
            self.last_error = "Telegram не настроен"
            return False
        self.last_error = ""
        if sync:
            return self._tg(text)
        threading.Thread(target=self._tg, args=(text,), daemon=True).start()
        return True

    def _tg(self, text: str) -> bool:
        try:
            import httpx
            r = httpx.post(f"https://api.telegram.org/bot{self.st.tg_token}/sendMessage",
                           json={"chat_id": self.st.tg_chat, "text": text, "disable_web_page_preview": True}, timeout=10)
            r.raise_for_status()
            return True
        except Exception as e:   # noqa: BLE001
            self._record_error("telegram", str(self.st.tg_chat), e)
            return False

    def email(self, to: str, subject: str, body: str, sync: bool = False) -> bool:
        if not to:
            self.last_error = "не указан адрес получателя"
            return False
        if self.st.send_inline:
            self.last_error = ""
            self.outbox.append(("email", to, subject, body))
            return True
        if not (self.st.smtp_host and self.st.mail_from):
            self.last_error = "почта не настроена"
            return False
        self.last_error = ""
        if sync:
            return self._mail(to, subject, body)
        threading.Thread(target=self._mail, args=(to, subject, body), daemon=True).start()
        return True

    def _mail(self, to: str, subject: str, body: str) -> bool:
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
        except Exception as e:   # noqa: BLE001
            self._record_error("email", to, e)
            return False
