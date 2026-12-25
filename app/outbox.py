"""Очередь записи в CRM: повторяет попытки, пока CRM не примет изменения."""
import json
import logging
from datetime import timedelta

from sqlalchemy import select

from . import config
from .models import Outbox, utcnow

log = logging.getLogger(__name__)
MAX_DELAY_SECONDS = 30


def enqueue(db, key: str, lead_id: int, op_type: str, payload: dict):
    """Не коммитит: задание сохраняется вместе с изменением, которое его породило."""
    db.add(Outbox(operation_key=key, lead_id=lead_id, op_type=op_type,
                  payload=json.dumps(payload, ensure_ascii=False)))


def deliver(session_factory, crm, *, ignore_delay: bool = False) -> int:
    """Доставить готовые задания. Все операции можно безопасно повторять."""
    done = 0
    blocked: set[int] = set()  # порядок внутри сделки: пока не ушло раннее, поздние ждут
    with session_factory() as db:
        for job in db.scalars(select(Outbox).where(Outbox.status == "pending").order_by(Outbox.id)):
            if job.lead_id in blocked:
                continue
            if not ignore_delay and job.next_attempt_at > utcnow():
                blocked.add(job.lead_id)
                continue
            payload = json.loads(job.payload)
            try:
                if job.op_type == "note":
                    crm.add_note(job.lead_id, payload["text"], job.operation_key)
                else:
                    stage = config.STAGE_PAID if job.op_type == "paid" else None
                    crm.update_lead(job.lead_id, payload, stage)
                job.status, job.last_error = "done", None
                done += 1
            except Exception as exc:
                job.last_error = str(exc)
                job.next_attempt_at = utcnow() + timedelta(
                    seconds=min(2 ** min(job.attempts + 1, 10), MAX_DELAY_SECONDS))
                blocked.add(job.lead_id)
                log.warning("CRM: %s, попытка %d: %s", job.op_type, job.attempts + 1, exc)
            job.attempts += 1
            db.commit()
    return done
