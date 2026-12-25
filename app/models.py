from datetime import datetime, timezone

from sqlalchemy import DateTime, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def utcnow() -> datetime:
    """UTC без зоны: SQLite зону не хранит."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        # Последний рубеж от дублей: два одновременных вебхука не создадут два активных счёта.
        Index("uq_active_payment", "lead_id", unique=True, sqlite_where=text("status = 'pending'"),
              postgresql_where=text("status = 'pending'")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    token: Mapped[str] = mapped_column(String(64), unique=True)  # адрес страницы оферты
    lead_id: Mapped[int] = mapped_column(Integer, index=True)
    client_name: Mapped[str] = mapped_column(String(255))
    complex_name: Mapped[str] = mapped_column(String(255))
    unit: Mapped[str] = mapped_column(String(255))
    amount_kopecks: Mapped[int] = mapped_column(Integer)
    order_id: Mapped[str] = mapped_column(String(64), unique=True)
    payment_url: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | paid | cancelled
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Outbox(Base):
    """Задания на запись в CRM. Создаются в одной транзакции с платежом."""
    __tablename__ = "outbox"

    id: Mapped[int] = mapped_column(primary_key=True)
    operation_key: Mapped[str] = mapped_column(String(128), unique=True)
    lead_id: Mapped[int] = mapped_column(Integer)
    op_type: Mapped[str] = mapped_column(String(16))  # fields | paid | note
    payload: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | done
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_error: Mapped[str | None] = mapped_column(Text)
