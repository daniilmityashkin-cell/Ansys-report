from __future__ import annotations
import datetime as dt
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    created: Mapped[dt.datetime] = mapped_column(DateTime, default=now)
    subscription_until: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    consent_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)      # согласие на обработку персональных данных
    email_key: Mapped[str | None] = mapped_column(String(254), nullable=True, index=True)  # почта без псевдонимов (точки, +метки): защита от дублей
    reg_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    credits: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)          # остаток генераций из купленных пакетов
    # CRM: откуда пришёл (первое касание), статус и заметка менеджера
    source: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)     # utm_source или домен перехода; «прямой заход»
    utm_medium: Mapped[str | None] = mapped_column(String(120), nullable=True)
    utm_campaign: Mapped[str | None] = mapped_column(String(200), nullable=True)
    referrer: Mapped[str | None] = mapped_column(String(500), nullable=True)
    landing: Mapped[str | None] = mapped_column(String(300), nullable=True)
    crm_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    crm_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    phone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    company: Mapped[str | None] = mapped_column(String(200), nullable=True)
    email_verified: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    email_verified_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    report_profile: Mapped[str | None] = mapped_column(Text, nullable=True)               # white-label профиль исполнителя (JSON)
    generations: Mapped[list["Generation"]] = relationship(back_populates="user")

    @property
    def credit_count(self) -> int:
        return self.credits or 0


class Generation(Base):
    """Заказ: замеры → геометрия. Статусы: draft (проверка пройдена, не оплачено) → paid → running → done | error."""
    __tablename__ = "generations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    created: Mapped[dt.datetime] = mapped_column(DateTime, default=now)
    summary: Mapped[str] = mapped_column(Text, default="{}")       # JSON: итоги проверки по допускам
    error: Mapped[str] = mapped_column(Text, default="")
    data_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)   # отпечаток замеров (одни и те же данные на разных аккаунтах)
    charged: Mapped[str | None] = mapped_column(String(10), nullable=True)                # как оплачена: credit | free | payment | refunded
    agent_stage: Mapped[str | None] = mapped_column(String(30), nullable=True, index=True)
    agent_updated: Mapped[float | None] = mapped_column(Float, nullable=True)
    user: Mapped[User] = relationship(back_populates="generations")


class Payment(Base):
    __tablename__ = "payments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))                   # generation | pack
    qty: Mapped[int | None] = mapped_column(Integer, nullable=True)  # для пакета: число генераций
    generation_id: Mapped[int | None] = mapped_column(ForeignKey("generations.id"), nullable=True)
    amount_rub: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)     # pending | paid | canceled
    provider: Mapped[str] = mapped_column(String(30), default="fake")
    provider_id: Mapped[str] = mapped_column(String(100), default="")
    created: Mapped[dt.datetime] = mapped_column(DateTime, default=now)
    paid_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    method: Mapped[str | None] = mapped_column(String(40), nullable=True)                  # способ оплаты у провайдера: bank_card, sbp, …


class Event(Base):
    """Действия посетителей и клиентов для CRM: визит, регистрация, заказ, нагрузки, оплата, готовый отчёт …"""
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created: Mapped[dt.datetime] = mapped_column(DateTime, default=now, index=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    visitor: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)    # анонимный id посетителя (сессия)
    source: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    path: Mapped[str | None] = mapped_column(String(300), nullable=True)
    meta: Mapped[str] = mapped_column(Text, default="{}")
    sent_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True, index=True)   # отправлено в CRM (crm_sync)


class InvoiceRequest(Base):
    """Запрос счёта / КП для юридических лиц (B2B)."""
    __tablename__ = "invoice_requests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created: Mapped[dt.datetime] = mapped_column(DateTime, default=now, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(20), default="new", index=True)              # new | invoiced | paid | canceled
    kind: Mapped[str] = mapped_column(String(20), default="pack")                           # generation | pack | custom
    qty: Mapped[int | None] = mapped_column(Integer, nullable=True)
    amount_rub: Mapped[int | None] = mapped_column(Integer, nullable=True)
    generation_id: Mapped[int | None] = mapped_column(ForeignKey("generations.id"), nullable=True)
    company: Mapped[str] = mapped_column(String(200))
    inn: Mapped[str] = mapped_column(String(20), default="")
    kpp: Mapped[str] = mapped_column(String(20), default="")
    contact_name: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(254), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    comment: Mapped[str] = mapped_column(Text, default="")
    admin_note: Mapped[str] = mapped_column(Text, default="")
    credited: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)

