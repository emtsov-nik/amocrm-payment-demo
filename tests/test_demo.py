from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import config, gost_qr
from app.external import ExternalError
from app.invoice import create_invoice, reconcile
from app.main import create_app
from app.models import Outbox, Payment
from app.outbox import deliver
from app.payments import confirm_payment, poll_bank

LEAD = 1001


@pytest.fixture
def app(tmp_path):
    return create_app(f"sqlite:///{tmp_path}/test.db", background=False)


@pytest.fixture
def client(app):
    return TestClient(app, follow_redirects=False)


def webhook(client, lead_id=LEAD, stage=config.STAGE_INVOICE, token=config.WEBHOOK_SECRET):
    return client.post(f"/webhook/amo?token={token}", data={
        "leads[status][0][id]": lead_id, "leads[status][0][status_id]": stage})


def payments(app):
    with app.state.sessions() as db:
        return db.scalars(select(Payment).order_by(Payment.id)).all()


def to_invoice_stage(app, lead_id=LEAD):
    app.state.crm.move_by_manager(lead_id, config.STAGE_INVOICE)


def issue(app, **kw):
    return create_invoice(app.state.sessions, app.state.crm, app.state.bank, LEAD, **kw)


def test_full_path(app, client):
    to_invoice_stage(app)
    assert webhook(client).json() == {"processed": {"1001": "created"}}
    deliver(app.state.sessions, app.state.crm)
    lead = app.state.crm.leads[LEAD]
    assert lead["fields"]["Ссылка на оплату"].endswith(payments(app)[0].token)

    token = payments(app)[0].token
    assert "Принять и оплатить" in client.get(f"/offer/{token}").text
    bank_url = client.post(f"/offer/{token}/accept").headers["location"]
    client.post(bank_url + "/pay")
    deliver(app.state.sessions, app.state.crm)

    assert payments(app)[0].status == "paid" and payments(app)[0].accepted_at
    assert lead["stage"] == config.STAGE_PAID
    assert lead["fields"]["Статус оплаты"] == "Оплачено"
    assert "Оплачено" in client.get(f"/offer/{token}").text


def test_board_opens(client):
    assert client.get("/").status_code == 200
    assert len(client.get("/demo/state").json()["leads"]) == 4


def test_webhook_needs_token(client):
    assert webhook(client, token="wrong").status_code == 403


def test_repeated_and_parallel_webhooks_make_one_invoice(app):
    to_invoice_stage(app)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: issue(app), range(8)))
    assert results.count("created") == 1
    assert set(results) == {"created", "already_pending"}
    assert len(payments(app)) == 1


def test_callback_is_not_trusted(app, client):
    to_invoice_stage(app)
    issue(app)
    order = payments(app)[0].order_id
    assert client.post(f"/payment/callback?mdOrder={order}").json() == {"status": "not_paid"}
    assert payments(app)[0].status == "pending"


def test_crm_outage_does_not_lose_payment(app):
    to_invoice_stage(app)
    issue(app)
    deliver(app.state.sessions, app.state.crm)
    order = payments(app)[0].order_id
    app.state.crm.down = True
    app.state.bank.pay(order)
    assert confirm_payment(app.state.sessions, app.state.bank, order) == "paid"
    assert deliver(app.state.sessions, app.state.crm) == 0
    assert app.state.crm.leads[LEAD]["stage"] == config.STAGE_INVOICE

    app.state.crm.down = False
    deliver(app.state.sessions, app.state.crm, ignore_delay=True)
    deliver(app.state.sessions, app.state.crm, ignore_delay=True)
    lead = app.state.crm.leads[LEAD]
    assert lead["stage"] == config.STAGE_PAID
    assert [n["text"] for n in lead["notes"]].count("Оплата получена.") == 1
    with app.state.sessions() as db:
        assert not db.scalars(select(Outbox).where(Outbox.status == "pending")).all()


def test_webhook_asks_to_retry_when_crm_is_down(app, client):
    to_invoice_stage(app)
    app.state.crm.down = True
    assert webhook(client).status_code == 502
    assert payments(app) == []


def test_lost_webhook_and_lost_callback_are_recovered(app):
    to_invoice_stage(app)
    s = app.state
    assert reconcile(s.sessions, s.crm, s.bank) == 1
    assert reconcile(s.sessions, s.crm, s.bank) == 0
    s.bank.pay(payments(app)[0].order_id)
    assert poll_bank(s.sessions, s.bank) == 1
    assert poll_bank(s.sessions, s.bank) == 0


def test_payment_by_replaced_link_is_accepted(app):
    to_invoice_stage(app)
    issue(app)
    assert issue(app, reissue=True) == "created"
    old, new = payments(app)
    assert (old.status, new.status) == ("cancelled", "pending")
    app.state.bank.pay(old.order_id)
    poll_bank(app.state.sessions, app.state.bank)
    old, new = payments(app)
    assert (old.status, new.status) == ("paid", "cancelled")


def test_second_payment_is_flagged(app):
    to_invoice_stage(app)
    issue(app)
    issue(app, reissue=True)
    for p in payments(app):
        app.state.bank.pay(p.order_id)
    poll_bank(app.state.sessions, app.state.bank)
    deliver(app.state.sessions, app.state.crm)
    assert any("вторая оплата" in n["text"] for n in app.state.crm.leads[LEAD]["notes"])


def test_bank_outage_leaves_no_trace(app):
    to_invoice_stage(app)
    app.state.bank.down = True
    with pytest.raises(ExternalError):
        issue(app)
    assert payments(app) == []


def test_lead_without_object_gets_a_note(app):
    to_invoice_stage(app, 1004)
    s = app.state
    assert create_invoice(s.sessions, s.crm, s.bank, 1004) == "no_object"
    assert "не выбран объект" in s.crm.leads[1004]["notes"][0]["text"]


def test_qr_payload():
    payload = gost_qr.build_payload({**gost_qr.DEMO_PAYEE, "name": "ООО |Демо=Тест"},
                                    2_000_000, "Бронь " * 200)
    assert payload.startswith("ST00011|Name=ООО Демо Тест|PersonalAcc=")
    assert "Sum=2000000" in payload
    assert len(payload.encode("cp1251")) <= gost_qr.MAX_BYTES
    with pytest.raises(ValueError, match="BIC"):
        gost_qr.build_payload({**gost_qr.DEMO_PAYEE, "bic": ""}, 100, "x")
