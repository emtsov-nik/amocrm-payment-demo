"""
QR для оплаты переводом по ГОСТ Р 56042-2014.

Запасной способ, если страница банка у клиента не открывается. Данные кодируются
в windows-1251 и передаются в генератор байтами, чтобы он не добавлял заголовок ECI:
часть банковских приложений такой код не читает.
"""
import re

import segno

HEADER = "ST00011"  # формат ST0001, кодировка 1 = windows-1251
MAX_BYTES = 500
REQUIRED = (("Name", "name"), ("PersonalAcc", "account"), ("BankName", "bank"),
            ("BIC", "bic"), ("CorrespAcc", "corr_account"))

# Реквизиты вымышленные, перевод по ним невозможен
DEMO_PAYEE = {"name": "ООО Демо Застройщик", "account": "0" * 20, "bank": "Тестовый банк",
              "bic": "0" * 9, "corr_account": "0" * 20}


def clean(value) -> str:
    """Символы | и = служебные: внутри значения они сломали бы разбор остальных полей."""
    return re.sub(r"[\s|=\x00-\x1f\x7f]+", " ", str(value or "")).strip()


def build_payload(payee: dict, amount_kopecks: int, purpose: str) -> str:
    missing = [tag for tag, key in REQUIRED if not clean(payee.get(key))]
    if missing:
        raise ValueError("Не заполнены реквизиты: " + ", ".join(missing))
    base = "|".join([HEADER, *(f"{tag}={clean(payee[key])}" for tag, key in REQUIRED),
                     f"Sum={amount_kopecks}", "Purpose="])
    room = MAX_BYTES - len(base.encode("cp1251", "replace"))
    # В cp1251 один символ занимает один байт, поэтому можно резать по символам
    return base + clean(purpose)[:max(room, 0)].rstrip()


def render_svg(payload: str) -> str:
    code = segno.make(payload.encode("cp1251", "replace"), error="m", micro=False)
    return code.svg_inline(omitsize=True, border=4, dark="#000", light="#fff")
