"""Synthetic Turkish personal data and test scenarios.

All values are generated. TCKN, VKN and IBAN values have valid check digits but are
random, so they may coincide with real numbers by chance; never use them outside tests.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from .names import FIRST_NAMES, SURNAMES
from .recognizers import EMAIL, IBAN, PERSON, PHONE, PLATE, TCKN, VKN, tckn_is_valid, vkn_is_valid

_FIRST = sorted(FIRST_NAMES)
_PLATE_LETTERS = "ABCDEFGHIJKLMNOPRSTUVYZ"


def tckn(rng: random.Random) -> str:
    d = [rng.randint(1, 9)] + [rng.randint(0, 9) for _ in range(8)]
    d.append((sum(d[0:9:2]) * 7 - sum(d[1:8:2])) % 10)
    d.append(sum(d) % 10)
    return "".join(map(str, d))


def invalid_11_digits(rng: random.Random) -> str:
    while True:
        value = str(rng.randint(10**10, 10**11 - 1))
        if not tckn_is_valid(value):
            return value


def vkn(rng: random.Random) -> str:
    while True:
        value = "".join(str(rng.randint(0, 9)) for _ in range(9))
        for check in range(10):
            if vkn_is_valid(value + str(check)):
                return value + str(check)


def iban(rng: random.Random, spaced: bool = False) -> str:
    bban = "".join(str(rng.randint(0, 9)) for _ in range(5)) + "0" + "".join(str(rng.randint(0, 9)) for _ in range(16))
    numeric = int(bban + "2927" + "00")  # T=29, R=27, check digits 00
    value = f"TR{98 - numeric % 97:02d}{bban}"
    if spaced:
        return " ".join(value[i:i + 4] for i in range(0, len(value), 4))
    return value


def phone(rng: random.Random) -> str:
    area = f"5{rng.choice('0345')}{rng.randint(0, 9)}"
    a, b, c = rng.randint(100, 999), rng.randint(10, 99), rng.randint(10, 99)
    return rng.choice([
        f"0{area} {a} {b} {c}",
        f"+90 {area} {a} {b} {c}",
        f"0{area}{a}{b}{c}",
        f"({area}) {a} {b} {c}",
        f"+90{area}{a}{b}{c}",
    ])


def landline(rng: random.Random) -> str:
    area = rng.choice(["212", "216", "312", "232", "224", "242", "322", "332"])
    return f"0{area} {rng.randint(100, 999)} {rng.randint(10, 99)} {rng.randint(10, 99)}"


def plate(rng: random.Random) -> str:
    prov = f"{rng.randint(1, 81):02d}"
    n_letters = rng.choice([1, 2, 3])
    letters = "".join(rng.choice(_PLATE_LETTERS) for _ in range(n_letters))
    digits = {1: 4, 2: rng.choice([3, 4]), 3: rng.choice([2, 3])}[n_letters]
    num = str(rng.randint(10 ** (digits - 1), 10**digits - 1))
    return f"{prov} {letters} {num}"


def person(rng: random.Random) -> str:
    return f"{rng.choice(_FIRST)} {rng.choice(SURNAMES)}"


def email(rng: random.Random, name: str | None = None) -> str:
    table = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    base = (name or person(rng)).translate(table).lower().replace(" ", rng.choice([".", "_", ""]))
    return f"{base}{rng.randint(1, 99)}@{rng.choice(['ornek.com.tr', 'example.com', 'posta.test'])}"


@dataclass
class Sample:
    text: str
    entities: list[tuple[str, str]] = field(default_factory=list)  # (type, value) present in text
    scenario: str = ""


_SCENARIOS = [
    ("musteri_hizmetleri",
     "Merhaba, ben {PERSON}. T.C. kimlik numaram {TCKN}. Kartımın limitini öğrenmek istiyorum. "
     "Bana {PHONE} numarasından ulaşabilirsiniz."),
    ("musteri_hizmetleri",
     "Sayın yetkili, {PERSON} adına kayıtlı {PLATE} plakalı aracın sigorta poliçesini yenilemek istiyorum. "
     "E-posta adresim {EMAIL}."),
    ("ik_yazisma",
     "Yeni çalışanımız {PERSON} için bordro kaydı açılacak. TC: {TCKN}, maaş hesabı IBAN: {IBAN}. "
     "İletişim: {EMAIL}, cep {PHONE}."),
    ("ik_yazisma",
     "İzin talebi: {PERSON} 3 gün yıllık izin istiyor. Kimlik no {TCKN}. Onayınızı rica ederim."),
    ("siparis_eposta",
     "Sipariş no SIP-2026-{ORDER} için fatura bilgileri: firma vergi no {VKN}, ödeme IBAN {IBAN}. "
     "Teslimat sorumlusu {PERSON}, tel {PHONE}."),
    ("siparis_eposta",
     "Merhaba, {DATE} tarihli {AMOUNT} TL tutarındaki siparişin faturası VKN {VKN} ile kesilsin. "
     "Sevkiyat {PLATE} plakalı araçla yapılacak."),
    ("sozlesme_ozeti",
     "Kira sözleşmesi özeti: Kiracı {PERSON} (TCKN {TCKN}), kiraya veren şirketin vergi kimlik numarası {VKN}. "
     "Aylık kira {AMOUNT} TL, {IBAN} hesabına ödenecek."),
    ("sozlesme_ozeti",
     "Hizmet sözleşmesi taraflarından {PERSON} ile iletişim için {EMAIL} ve {PHONE} kullanılacaktır. "
     "Sözleşme {DATE} tarihinde yürürlüğe girer."),
]


def _fill(template: str, rng: random.Random) -> Sample:
    sample = Sample(text="")
    out = []
    i = 0
    while i < len(template):
        if template[i] == "{":
            j = template.index("}", i)
            slot = template[i + 1:j]
            if slot == "TCKN":
                value = tckn(rng)
            elif slot == "VKN":
                value = vkn(rng)
            elif slot == "IBAN":
                value = iban(rng, spaced=rng.random() < 0.5)
            elif slot == "PHONE":
                value = phone(rng)
            elif slot == "EMAIL":
                value = email(rng)
            elif slot == "PLATE":
                value = plate(rng)
            elif slot == "PERSON":
                value = person(rng)
            elif slot == "ORDER":
                value = f"{rng.randint(0, 999999):06d}"
            elif slot == "DATE":
                value = f"{rng.randint(1, 28):02d}.{rng.randint(1, 12):02d}.2026"
            elif slot == "AMOUNT":
                value = f"{rng.randint(1, 999)}.{rng.randint(0, 999):03d},{rng.randint(0, 99):02d}"
            else:
                raise ValueError(slot)
            if slot in (TCKN, VKN, IBAN, PHONE, EMAIL, PLATE, PERSON):
                sample.entities.append((slot, value))
            out.append(value)
            i = j + 1
        else:
            out.append(template[i])
            i += 1
    sample.text = "".join(out)
    return sample


def scenarios(n: int, seed: int = 42) -> list[Sample]:
    rng = random.Random(seed)
    result = []
    for k in range(n):
        name, template = _SCENARIOS[k % len(_SCENARIOS)]
        s = _fill(template, rng)
        s.scenario = name
        result.append(s)
    return result


def unlabeled_vkn_samples(n: int, seed: int = 43) -> list[Sample]:
    """VKN without any label next to it: the hard case, reported separately."""
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        value = vkn(rng)
        out.append(Sample(f"Faturadaki numara {value} olarak görünüyor.", [(VKN, value)], "vkn_etiketsiz"))
    return out


def negatives(n: int, seed: int = 44) -> list[Sample]:
    """Texts with numbers that look like personal data but are not."""
    rng = random.Random(seed)
    makers = [
        lambda: f"Sipariş numaranız {invalid_11_digits(rng)} olarak kaydedildi.",
        lambda: f"Kargo takip no: {rng.randint(10**10, 10**11 - 1)}",  # random 11 digits, ~1% pass the check
        lambda: f"Ürün kodu {rng.randint(10**9, 10**10 - 1)} stokta yok.",  # random 10 digits
        lambda: f"Fatura tarihi {rng.randint(1, 28):02d}.{rng.randint(1, 12):02d}.2026, tutar "
                f"{rng.randint(1, 999)}.{rng.randint(0, 999):03d},{rng.randint(0, 99):02d} TL.",
        lambda: f"Toplantı {rng.randint(9, 17)}:{rng.choice(['00', '30'])}'da, oda {rng.randint(100, 999)}.",
        lambda: f"Referans TR{rng.randint(10, 99)}{rng.randint(10**21, 10**22 - 1)} geçersiz.",  # random, ~1% valid
        lambda: f"Seri no SN-{rng.randint(10**7, 10**8 - 1)}-{rng.randint(10, 99)}, model {rng.randint(1000, 9999)}.",
        lambda: f"Rapor {rng.randint(2020, 2026)} yılı {rng.randint(1, 4)}. çeyrek, {rng.randint(10, 99)} sayfa.",
        lambda: "Ankara Ticaret Odası toplantısı Salı günü yapılacak.",
        lambda: f"Sözleşmenin {rng.randint(1, 30)}. maddesi ve {rng.randint(2, 9)} numaralı ek geçerlidir.",
    ]
    return [Sample(makers[k % len(makers)](), [], "negatif") for k in range(n)]


def landline_samples(n: int, seed: int = 45) -> list[Sample]:
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        value = landline(rng)
        out.append(Sample(f"Şube telefonu {value}, hafta içi açık.", [(PHONE, value)], "sabit_hat"))
    return out
