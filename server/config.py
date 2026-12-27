"""Настройки сайта из переменных окружения (префикс ASR_). Секреты в репозиторий не кладутся."""
from __future__ import annotations
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")


def _packs(text: str) -> dict:
    out = {}
    for part in text.split(","):
        n, _, price = part.partition(":")
        if n.strip().isdigit() and price.strip().isdigit():
            out[int(n)] = int(price)
    return dict(sorted(out.items()))


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("ASR_DATA_DIR", "server_data")))
    db_url: str = field(default_factory=lambda: os.environ.get("ASR_DB_URL", ""))
    secret_key: str = field(default_factory=lambda: os.environ.get("ASR_SECRET") or "")      # пусто: берётся из data_dir/secret.key (создаётся один раз, сессии и токены помощника переживают перезапуск)
    https_only: bool = field(default_factory=lambda: _bool("ASR_HTTPS_ONLY", False))     # на боевом сервере: 1
    base_url: str = field(default_factory=lambda: os.environ.get("ASR_BASE_URL", "http://127.0.0.1:8000"))
    payment_provider: str = field(default_factory=lambda: os.environ.get("ASR_PAYMENT_PROVIDER", "fake"))
    price_generation_rub: int = field(default_factory=lambda: int(os.environ.get("ASR_PRICE_GENERATION", "1500")))
    packs: dict = field(default_factory=lambda: _packs(os.environ.get("ASR_PACKS", "10:12000,25:27500,50:50000")))   # размер пакета: цена, ₽
    max_upload_bytes: int = field(default_factory=lambda: int(os.environ.get("ASR_MAX_UPLOAD", str(2_000_000))))
    inline_jobs: bool = field(default_factory=lambda: _bool("ASR_INLINE_JOBS", False))   # тесты: считать в этом же процессе
    max_reg_per_ip: int = field(default_factory=lambda: int(os.environ.get("ASR_MAX_REG_PER_IP", "3")))     # регистраций с одного IP за сутки
    max_drafts_per_day: int = field(default_factory=lambda: int(os.environ.get("ASR_MAX_DRAFTS_PER_DAY", "30")))
    public_url: str = field(default_factory=lambda: os.environ.get("ASR_PUBLIC_URL", ""))      # адрес сайта для помощника на компьютере заказчика (если за прокси)
    trust_proxy: bool = field(default_factory=lambda: _bool("ASR_TRUST_PROXY", False))          # IP клиента из X-Forwarded-For (за прокси)
    demo: bool = field(default_factory=lambda: _bool("ASR_DEMO", False))          # демо-версия для показа: сборка отчёта в Ansys отключена
    first_generation_free: bool = field(default_factory=lambda: _bool("ASR_FIRST_FREE", False))  # первая генерация на аккаунте бесплатна
    unlimited_emails: frozenset = field(default_factory=lambda: frozenset(
        e.strip().lower() for e in os.environ.get("ASR_UNLIMITED_EMAILS", "").split(",") if e.strip()))   # аккаунты без лимита генераций (владелец, тесты)
    admin_emails: frozenset = field(default_factory=lambda: frozenset(
        e.strip().lower() for e in os.environ.get("ASR_ADMIN_EMAILS", "").split(",") if e.strip()))      # доступ в CRM /admin
    crm_url: str = field(default_factory=lambda: os.environ.get("ASR_CRM_URL", "").strip())        # CRM (crm/): адрес, например http://127.0.0.1:8100
    crm_token: str = field(default_factory=lambda: os.environ.get("ASR_CRM_TOKEN", "").strip())    # токен API CRM (CRM_API_TOKEN)
    server_calc: bool = field(default_factory=lambda: _bool("ASR_SERVER_CALC", True))   # расчёт в Ansys на нашем сервере (очередь), а не у заказчика
    worker_token: str = field(default_factory=lambda: os.environ.get("ASR_WORKER_TOKEN", "").strip())   # токен расчётного сервера (пусто - data_dir/worker_token.txt)
    workers: int = field(default_factory=lambda: int(os.environ.get("ASR_WORKERS", "2")))
    # почта (сброс пароля, подтверждение email); пусто — письма пишутся в data_dir/mail_outbox.log
    smtp_host: str = field(default_factory=lambda: os.environ.get("ASR_SMTP_HOST", "").strip())
    smtp_port: int = field(default_factory=lambda: int(os.environ.get("ASR_SMTP_PORT", "465").strip() or "465"))
    smtp_user: str = field(default_factory=lambda: os.environ.get("ASR_SMTP_USER", "").strip())
    smtp_password: str = field(default_factory=lambda: os.environ.get("ASR_SMTP_PASSWORD", "").strip())
    mail_from: str = field(default_factory=lambda: os.environ.get("ASR_MAIL_FROM", "").strip())
    mail_inline: bool = False                                                              # тесты: складывать письма в mailer.outbox
    require_verified_email: bool = field(default_factory=lambda: _bool("ASR_REQUIRE_EMAIL_VERIFY", False))
    # реквизиты и контакты для оферты и политики (можно заполнить позже после регистрации ИП/ООО)
    legal_name: str = field(default_factory=lambda: os.environ.get("ASR_LEGAL_NAME", "").strip())
    legal_inn: str = field(default_factory=lambda: os.environ.get("ASR_LEGAL_INN", "").strip())
    legal_ogrn: str = field(default_factory=lambda: os.environ.get("ASR_LEGAL_OGRN", "").strip())
    legal_address: str = field(default_factory=lambda: os.environ.get("ASR_LEGAL_ADDRESS", "").strip())
    contact_email: str = field(default_factory=lambda: os.environ.get("ASR_CONTACT_EMAIL", "").strip())
    contact_phone: str = field(default_factory=lambda: os.environ.get("ASR_CONTACT_PHONE", "").strip())
    # автоочистка диска (0 — отключено)
    retention_days: int = field(default_factory=lambda: int(os.environ.get("ASR_RETENTION_DAYS", "30").strip() or "30"))
    draft_ttl_days: int = field(default_factory=lambda: int(os.environ.get("ASR_DRAFT_TTL_DAYS", "14").strip() or "14"))
    studio_ttl_hours: int = field(default_factory=lambda: int(os.environ.get("ASR_STUDIO_TTL_HOURS", "24").strip() or "24"))
    report_retention_days: int = field(default_factory=lambda: int(os.environ.get("ASR_REPORT_RETENTION_DAYS", "0").strip() or "0"))

    def __post_init__(self):
        self.data_dir = Path(self.data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if not self.db_url:
            self.db_url = f"sqlite:///{(self.data_dir / 'site.db').as_posix()}"
        (self.data_dir / "generations").mkdir(exist_ok=True)
        if not self.worker_token:
            wf = self.data_dir / "worker_token.txt"
            if wf.exists() and wf.read_text(encoding="utf-8").strip():
                self.worker_token = wf.read_text(encoding="utf-8").strip()
            else:
                self.worker_token = secrets.token_urlsafe(24)
                wf.write_text(self.worker_token, encoding="utf-8")
        if not self.secret_key:
            kf = self.data_dir / "secret.key"
            if kf.exists() and kf.read_text(encoding="utf-8").strip():
                self.secret_key = kf.read_text(encoding="utf-8").strip()
            else:
                self.secret_key = secrets.token_urlsafe(32)
                kf.write_text(self.secret_key, encoding="utf-8")
