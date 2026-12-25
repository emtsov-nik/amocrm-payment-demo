"""Настройки. Все значения по умолчанию демонстрационные."""
import os

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./demo.db")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "demo-webhook-secret")
BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8010")
PAYMENT_LIFETIME_HOURS = int(os.getenv("PAYMENT_LIFETIME_HOURS", "48"))

STAGE_NEW = 1
STAGE_INVOICE = 2  # на этом этапе сервис выставляет счёт
STAGE_PAID = 3  # сюда сделка переходит после оплаты
STAGES = {
    STAGE_NEW: "Новая сделка",
    STAGE_INVOICE: "Счёт на бронь выставлен",
    STAGE_PAID: "Счёт на бронь оплачен",
}
