"""
Имитации внешних систем: CRM и банка.

Хранят данные отдельно от базы сервиса, чтобы сбои были настоящими: заказ в банке
уже есть, а запись у нас ещё не сохранена, или деньги пришли, а CRM не отвечает.
В рабочем сервисе на их месте стоят HTTP-клиенты amoCRM и платёжного шлюза.
"""
import threading
import uuid
from copy import deepcopy

from . import config


class ExternalError(RuntimeError):
    pass


DEMO_LEADS = [
    (1001, "Алексей Примеров", "ЖК «Северный пример»", "Квартира 42, 5 этаж", 20_000),
    (1002, "Мария Образцова", "ЖК «Тестовая набережная»", "Квартира 117, 9 этаж", 30_000),
    (1003, "Илья Демонстрационный", "ЖК «Северный пример»", "Кладовая 8", 10_000),
    (1004, "Ольга Макетова", "", "Объект не выбран", 20_000),
]


class DemoCRM:
    def __init__(self):
        self.lock = threading.RLock()
        self.down = False
        self.leads = {
            i: {"id": i, "client": c, "complex": z, "unit": u, "amount": a,
                "stage": config.STAGE_NEW, "fields": {}, "notes": []}
            for i, c, z, u, a in DEMO_LEADS
        }

    def _check(self):
        if self.down:
            raise ExternalError("CRM не отвечает")

    # Вызовы API, которыми пользуется сервис
    def get_lead(self, lead_id: int) -> dict:
        with self.lock:
            self._check()
            if lead_id not in self.leads:
                raise KeyError(lead_id)
            return deepcopy(self.leads[lead_id])

    def leads_on_stage(self, stage: int) -> list[int]:
        with self.lock:
            self._check()
            return [i for i, lead in self.leads.items() if lead["stage"] == stage]

    def update_lead(self, lead_id: int, fields: dict, stage: int | None = None):
        with self.lock:
            self._check()
            self.leads[lead_id]["fields"].update(fields)
            if stage:
                self.leads[lead_id]["stage"] = stage

    def add_note(self, lead_id: int, text: str, key: str):
        """Повтор с тем же ключом не создаёт второе примечание."""
        with self.lock:
            self._check()
            notes = self.leads[lead_id]["notes"]
            if not any(n["key"] == key for n in notes):
                notes.append({"key": key, "text": text})

    # Действие менеджера в интерфейсе CRM: работает, даже если API недоступен
    def move_by_manager(self, lead_id: int, stage: int):
        with self.lock:
            self.leads[lead_id]["stage"] = stage

    def snapshot(self) -> list[dict]:
        with self.lock:
            return deepcopy(list(self.leads.values()))


class DemoBank:
    def __init__(self):
        self.lock = threading.RLock()
        self.down = False
        self.orders: dict[str, dict] = {}

    def _check(self):
        if self.down:
            raise ExternalError("Банк не отвечает")

    def register(self, lead_id: int, amount_kopecks: int) -> dict:
        with self.lock:
            self._check()
            order_id = uuid.uuid4().hex
            self.orders[order_id] = {"lead_id": lead_id, "amount": amount_kopecks, "status": "new"}
            return {"order_id": order_id, "payment_url": f"/demo/bank/{order_id}"}

    def is_paid(self, order_id: str) -> bool:
        with self.lock:
            self._check()
            return self.orders.get(order_id, {}).get("status") == "paid"

    def cancel(self, order_id: str):
        """Неоплаченный заказ шлюз отменять отказывается, и по нему можно заплатить."""
        with self.lock:
            self._check()
            raise ExternalError("Неоплаченный заказ отменить нельзя, он истечёт сам")

    def pay(self, order_id: str):
        with self.lock:
            self.orders[order_id]["status"] = "paid"
