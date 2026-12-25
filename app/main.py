import hmac
import logging
import re
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select

from . import config, gost_qr
from .db import make_session_factory
from .external import DemoBank, DemoCRM
from .invoice import create_invoice, reconcile
from .models import Outbox, Payment, utcnow
from .outbox import deliver
from .payments import confirm_payment, poll_bank

log = logging.getLogger(__name__)
HERE = Path(__file__).parent
SWITCHES = {"crm_down", "webhook_lost", "callback_lost"}


def rubles(kopecks: int) -> str:
    return f"{kopecks // 100:,}".replace(",", " ") + " ₽"


def create_app(database_url: str = config.DATABASE_URL, background: bool = True) -> FastAPI:
    sessions = make_session_factory(database_url)
    crm, bank = DemoCRM(), DemoBank()
    faults = {"webhook_lost": False, "callback_lost": False}
    stop = threading.Event()

    def worker():
        tick = 0
        while not stop.wait(1):
            tick += 1
            try:
                deliver(sessions, crm)
                if tick % 10 == 0:
                    poll_bank(sessions, bank)
                    if not crm.down:
                        reconcile(sessions, crm, bank)
            except Exception:
                log.exception("Фоновая задача")

    @asynccontextmanager
    async def lifespan(_app):
        thread = threading.Thread(target=worker, daemon=True) if background else None
        if thread:
            thread.start()
        yield
        stop.set()
        if thread:
            thread.join(timeout=5)

    app = FastAPI(title="Оплата брони: демо", lifespan=lifespan)
    app.state.sessions, app.state.crm, app.state.bank, app.state.faults = sessions, crm, bank, faults
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["rubles"] = rubles

    # ── Рабочие адреса сервиса ────────────────────────────────────────────

    @app.post("/webhook/amo")
    async def amo_webhook(request: Request, token: str = ""):
        """Принимает форму в формате amoCRM: leads[status][0][id], leads[status][0][status_id]."""
        if not hmac.compare_digest(token.encode(), config.WEBHOOK_SECRET.encode()):
            raise HTTPException(403, "Неверный токен")
        form = await request.form()
        results, retry = {}, False
        for key, value in form.items():
            match = re.fullmatch(r"leads\[(?:add|status)\]\[(\d+)\]\[id\]", key)
            if not match or not str(value).isdigit():
                continue
            status_id = form.get(key.replace("[id]", "[status_id]"))
            if status_id != str(config.STAGE_INVOICE):
                continue
            try:
                results[str(value)] = await run_in_threadpool(
                    create_invoice, sessions, crm, bank, int(value))
            except KeyError:
                results[str(value)] = "not_found"
            except Exception as exc:
                log.warning("Вебхук: сделка %s: %s", value, exc)
                results[str(value)], retry = "error", True
        return JSONResponse({"processed": results}, status_code=502 if retry else 200)

    @app.post("/payment/callback")
    def bank_callback(mdOrder: str):
        try:
            return {"status": confirm_payment(sessions, bank, mdOrder)}
        except Exception as exc:
            log.warning("Уведомление банка: %s", exc)
            raise HTTPException(502, "Не удалось проверить статус в банке") from exc

    def get_payment(token: str) -> Payment:
        with sessions() as db:
            payment = db.scalar(select(Payment).where(Payment.token == token))
        if not payment:
            raise HTTPException(404, "Счёт не найден")
        return payment

    @app.get("/offer/{token}", response_class=HTMLResponse)
    def offer(request: Request, token: str):
        payment = get_payment(token)
        state = payment.status
        if state == "pending" and payment.expires_at <= utcnow():
            state = "expired"
        purpose = f"Бронь, сделка {payment.lead_id}, {payment.client_name}. Без НДС"
        qr = gost_qr.render_svg(gost_qr.build_payload(
            gost_qr.DEMO_PAYEE, payment.amount_kopecks, purpose))
        return templates.TemplateResponse(request, "offer.html",
                                          {"p": payment, "state": state, "qr": qr})

    @app.post("/offer/{token}/accept")
    def accept(token: str):
        payment = get_payment(token)
        if payment.status != "pending" or payment.expires_at <= utcnow():
            return RedirectResponse(f"/offer/{token}", 303)
        with sessions() as db:
            row = db.get(Payment, payment.id)
            row.accepted_at = row.accepted_at or utcnow()
            db.commit()
        return RedirectResponse(payment.payment_url, 303)

    # ── Имитация CRM и банка ──────────────────────────────────────────────

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return templates.TemplateResponse(request, "index.html", {})

    @app.get("/demo/state")
    def state():
        with sessions() as db:
            payments = db.scalars(select(Payment).order_by(Payment.id)).all()
            jobs = db.scalars(select(Outbox).where(Outbox.status == "pending")).all()
        by_lead: dict[int, list] = {}
        for p in payments:
            by_lead.setdefault(p.lead_id, []).append(
                {"url": f"/offer/{p.token}", "status": p.status, "accepted": bool(p.accepted_at)})
        return {
            "stages": config.STAGES,
            "leads": [{**lead, "payments": by_lead.get(lead["id"], [])} for lead in crm.snapshot()],
            "queue": [{"lead_id": j.lead_id, "type": j.op_type, "attempts": j.attempts,
                       "error": j.last_error} for j in jobs],
            "faults": {**faults, "crm_down": crm.down},
        }

    def check_lead(lead_id: int):
        if lead_id not in crm.leads:
            raise HTTPException(404, "Сделка не найдена")

    @app.post("/demo/leads/{lead_id}/invoice")
    def manager_moves_lead(lead_id: int):
        """Менеджер переводит сделку на этап счёта, CRM шлёт вебхук."""
        check_lead(lead_id)
        if crm.leads[lead_id]["stage"] == config.STAGE_PAID:
            return {"result": "already_paid"}
        crm.move_by_manager(lead_id, config.STAGE_INVOICE)
        if faults["webhook_lost"]:
            return {"result": "webhook_lost"}
        try:
            return {"result": create_invoice(sessions, crm, bank, lead_id)}
        except Exception as exc:
            return {"result": "error", "detail": str(exc)}

    @app.post("/demo/leads/{lead_id}/reissue")
    def reissue(lead_id: int):
        check_lead(lead_id)
        try:
            return {"result": create_invoice(sessions, crm, bank, lead_id, reissue=True)}
        except Exception as exc:
            return {"result": "error", "detail": str(exc)}

    @app.post("/demo/faults/{name}")
    def toggle(name: str, on: bool):
        if name not in SWITCHES:
            raise HTTPException(404)
        if name == "crm_down":
            crm.down = on
        else:
            faults[name] = on
        return {"on": on}

    @app.get("/demo/bank/{order_id}", response_class=HTMLResponse)
    def bank_page(request: Request, order_id: str):
        if order_id not in bank.orders:
            raise HTTPException(404, "Заказ не найден")
        return templates.TemplateResponse(request, "bank.html",
                                          {"order_id": order_id, "order": bank.orders[order_id]})

    @app.post("/demo/bank/{order_id}/pay")
    def bank_pay(order_id: str):
        if order_id not in bank.orders:
            raise HTTPException(404, "Заказ не найден")
        bank.pay(order_id)
        if not faults["callback_lost"]:
            confirm_payment(sessions, bank, order_id)
        with sessions() as db:
            token = db.scalar(select(Payment.token).where(Payment.order_id == order_id))
        return RedirectResponse(f"/offer/{token}?from=bank" if token else "/", 303)

    return app
