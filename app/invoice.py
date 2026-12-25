"""Выставление счёта. Один и тот же путь для вебхука, сверки и замены счёта."""
import logging
import secrets
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import config
from .models import Payment, utcnow
from .outbox import enqueue

log = logging.getLogger(__name__)


def create_invoice(session_factory, crm, bank, lead_id: int, *, reissue: bool = False,
                   notify: bool = True) -> str:
    """
    Возвращает итог: created | already_pending | already_paid | wrong_stage | no_object.

    Сбой чтения сделки или банка пробрасывается: вебхук ответит 502, а сверка
    повторит попытку позже.
    """
    lead = crm.get_lead(lead_id)
    if lead["stage"] != config.STAGE_INVOICE:
        return "wrong_stage"

    with session_factory() as db:
        payments = db.scalars(select(Payment).where(Payment.lead_id == lead_id)).all()
        if any(p.status == "paid" for p in payments):
            return "already_paid"
        active = next((p for p in payments if p.status == "pending"), None)
        if active and not reissue and active.expires_at > utcnow():
            return "already_pending"

        if not lead["complex"]:
            if notify:
                crm.add_note(lead_id, "Счёт не выставлен: в сделке не выбран объект.", "no-object")
            return "no_object"

        amount = lead["amount"] * 100
        order = bank.register(lead_id, amount)
        try:
            if active:
                active.status = "cancelled"
                db.flush()
            payment = Payment(
                token=secrets.token_urlsafe(24), lead_id=lead_id, client_name=lead["client"],
                complex_name=lead["complex"], unit=lead["unit"], amount_kopecks=amount,
                order_id=order["order_id"], payment_url=order["payment_url"], status="pending",
                expires_at=utcnow() + timedelta(hours=config.PAYMENT_LIFETIME_HOURS),
            )
            db.add(payment)
            # Платёж и задания для CRM сохраняются одной транзакцией: ссылка не потеряется,
            # даже если CRM сейчас недоступна.
            url = f"{config.BASE_URL}/offer/{payment.token}"
            enqueue(db, f"link-{payment.order_id}", lead_id, "fields",
                    {"Ссылка на оплату": url, "Статус оплаты": "Ожидает оплаты"})
            enqueue(db, f"link-note-{payment.order_id}", lead_id, "note",
                    {"text": "Создан счёт на бронь, ссылка записана в сделку."})
            db.commit()
        except BaseException as exc:
            db.rollback()
            # Заказ в банке уже есть, а у нас его нет. Пробуем погасить.
            _cancel_quietly(bank, order["order_id"])
            if isinstance(exc, IntegrityError):
                return "already_pending"  # параллельный вебхук успел первым
            raise
        if active:
            _cancel_quietly(bank, active.order_id)
    return "created"


def reconcile(session_factory, crm, bank) -> int:
    """Страховка от потерянных вебхуков: ищет сделки на этапе счёта без самого счёта."""
    created = 0
    for lead_id in crm.leads_on_stage(config.STAGE_INVOICE):
        try:
            created += create_invoice(session_factory, crm, bank, lead_id, notify=False) == "created"
        except Exception:
            log.exception("Сверка: сделка %s", lead_id)
    return created


def _cancel_quietly(bank, order_id: str):
    try:
        bank.cancel(order_id)
    except Exception as exc:
        log.info("Заказ %s не отменён: %s", order_id[:8], exc)
