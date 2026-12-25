"""Подтверждение оплаты. Единая точка для уведомления банка и для опроса."""
import logging
from datetime import timedelta

from sqlalchemy import select, update

from .models import Payment, utcnow
from .outbox import enqueue

log = logging.getLogger(__name__)


def confirm_payment(session_factory, bank, order_id: str) -> str:
    """
    Возвращает: paid | already_paid | not_paid | not_found.

    Уведомлению на слово не верим: статус всегда перепроверяется запросом в банк.
    """
    with session_factory() as db:
        payment = db.scalar(select(Payment).where(Payment.order_id == order_id))
        if not payment:
            return "not_found"
        if payment.status == "paid":
            return "already_paid"
    if not bank.is_paid(order_id):
        return "not_paid"

    with session_factory() as db:
        payment = db.scalar(select(Payment).where(Payment.order_id == order_id))
        was_cancelled = payment.status == "cancelled"
        # Условное обновление: из двух одновременных подтверждений сработает одно.
        changed = db.execute(
            update(Payment).where(Payment.id == payment.id, Payment.status != "paid")
            .values(status="paid", paid_at=utcnow())
        ).rowcount
        if not changed:
            return "already_paid"
        duplicate = db.scalar(select(Payment.id).where(
            Payment.lead_id == payment.lead_id, Payment.status == "paid", Payment.id != payment.id))
        db.execute(update(Payment).where(
            Payment.lead_id == payment.lead_id, Payment.status == "pending").values(status="cancelled"))

        if duplicate:
            note = "Внимание: по сделке пришла вторая оплата. Проверьте, нужен ли возврат."
        elif was_cancelled:
            note = "Оплата получена по старому счёту: банк принял платёж после замены."
        else:
            note = "Оплата получена."
        enqueue(db, f"paid-{order_id}", payment.lead_id, "paid", {"Статус оплаты": "Оплачено"})
        enqueue(db, f"paid-note-{order_id}", payment.lead_id, "note", {"text": note})
        db.commit()
    return "paid"


def poll_bank(session_factory, bank) -> int:
    """
    Опрос на случай, если уведомление банка не дошло.

    Проверяются и заменённые счета: клиент может заплатить по старой ссылке.
    """
    with session_factory() as db:
        orders = db.scalars(select(Payment.order_id).where(
            Payment.status.in_(["pending", "cancelled"]),
            Payment.expires_at > utcnow() - timedelta(days=3))).all()
    confirmed = errors = 0
    for order_id in orders:
        try:
            confirmed += confirm_payment(session_factory, bank, order_id) == "paid"
        except Exception as exc:
            errors += 1
            log.warning("Опрос: заказ %s: %s", order_id[:8], exc)
    if errors and errors == len(orders):
        log.error("Опрос: банк недоступен, не проверен ни один из %d счетов", errors)
    return confirmed
