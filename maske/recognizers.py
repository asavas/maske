"""Turkish personal-data recognizers.

Every recognizer returns candidate entities with a confidence score. Checksum based
recognizers (TCKN, VKN, IBAN) only return values whose check digits are valid.
Overlapping candidates are resolved by score, then by length.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .names import FIRST_NAMES

# Entity type codes. They also appear in placeholders (<TCKN_1>) and in the policy file.
TCKN = "TCKN"
VKN = "VKN"
IBAN = "IBAN"
PHONE = "PHONE"
EMAIL = "EMAIL"
PLATE = "PLATE"
PERSON = "PERSON"
ADDRESS = "ADDRESS"

ENTITY_TYPES = (TCKN, VKN, IBAN, PHONE, EMAIL, PLATE, PERSON, ADDRESS)

# Entity types whose detection is weak by design (dictionary, not checksum).
LOW_CONFIDENCE_TYPES = frozenset({PERSON, ADDRESS})


@dataclass(frozen=True)
class Entity:
    type: str
    start: int
    end: int
    text: str
    score: float

    @property
    def normalized(self) -> str:
        """Value used to give the same placeholder to the same entity."""
        if self.type in (TCKN, VKN, PHONE):
            digits = re.sub(r"\D", "", self.text)
            if self.type == PHONE:
                return digits[-10:]
            return digits
        if self.type in (IBAN, PLATE):
            return re.sub(r"\s", "", self.text).upper()
        if self.type == EMAIL:
            return self.text.lower()
        return " ".join(self.text.split())


def tr_lower(text: str) -> str:
    """Lower-case with Turkish dotted/dotless i rules."""
    return text.replace("I", "ı").replace("İ", "i").lower()


def _context(text: str, start: int, keywords: tuple[str, ...], window: int = 30) -> bool:
    before = tr_lower(text[max(0, start - window):start])
    return any(k in before for k in keywords)


# --------------------------------------------------------------------------- checksums


def tckn_is_valid(value: str) -> bool:
    if len(value) != 11 or not value.isdigit() or value[0] == "0":
        return False
    d = [int(c) for c in value]
    if (sum(d[0:9:2]) * 7 - sum(d[1:8:2])) % 10 != d[9]:
        return False
    return sum(d[:10]) % 10 == d[10]


def vkn_is_valid(value: str) -> bool:
    if len(value) != 10 or not value.isdigit():
        return False
    d = [int(c) for c in value]
    total = 0
    for i in range(9):
        tmp = (d[i] + 9 - i) % 10
        if tmp == 0:
            continue
        v = (tmp * 2 ** (9 - i)) % 9
        total += 9 if v == 0 else v
    return (10 - total % 10) % 10 == d[9]


def iban_is_valid(value: str) -> bool:
    compact = re.sub(r"\s", "", value).upper()
    if not re.fullmatch(r"TR\d{24}", compact):
        return False
    rearranged = compact[4:] + compact[:4]
    numeric = "".join(str(int(c, 36)) for c in rearranged)
    return int(numeric) % 97 == 1


# --------------------------------------------------------------------------- recognizers

_TCKN_RE = re.compile(r"(?<![\d.,])([1-9]\d{10}|[1-9]\d{2} \d{3} \d{3} \d{2})(?![\d])")
_TCKN_CONTEXT = ("tc", "t.c", "kimlik", "tckn", "tckimlik", "tc no", "kimlik no", "identity")


def _find_tckn(text: str):
    for m in _TCKN_RE.finditer(text):
        digits = m.group(1).replace(" ", "")
        if tckn_is_valid(digits):
            score = 0.99 if _context(text, m.start(), _TCKN_CONTEXT) else 0.9
            yield Entity(TCKN, m.start(1), m.end(1), m.group(1), score)


_VKN_RE = re.compile(r"(?<![\d.,])(\d{10}|\d{3} \d{3} \d{4})(?![\d])")
_VKN_CONTEXT = ("vkn", "v.k.n", "vergi", "tax id", "tax no", "vergi no", "vergi kimlik")


def _find_vkn(text: str):
    for m in _VKN_RE.finditer(text):
        digits = m.group(1).replace(" ", "")
        if vkn_is_valid(digits):
            # Without a label a valid VKN is indistinguishable from one in ten random
            # 10-digit numbers, so the score stays below the default threshold.
            score = 0.95 if _context(text, m.start(), _VKN_CONTEXT, window=40) else 0.4
            yield Entity(VKN, m.start(1), m.end(1), m.group(1), score)


_IBAN_RE = re.compile(r"(?<![A-Za-z0-9])(TR\d{2}(?: ?\d){22})(?![\d])", re.IGNORECASE)


def _find_iban(text: str):
    for m in _IBAN_RE.finditer(text):
        if iban_is_valid(m.group(1)):
            yield Entity(IBAN, m.start(1), m.end(1), m.group(1), 0.99)


# Area code: mobile 5xx, landline 2xx-4xx.
_PHONE_RE = re.compile(
    r"(?<![\w+\-/.])"
    r"(?P<prefix>\+90[ -]?|0090[ -]?|0[ -]?)?"
    r"(?P<paren>\(?)(?P<area>[2-5]\d{2})(?P<sep1>\)?[ -]?)"
    r"(?P<a>\d{3})[ -]?(?P<b>\d{2})[ -]?(?P<c>\d{2})"
    r"(?![\w\-/])"
)
_PHONE_CONTEXT = ("tel", "telefon", "cep", "gsm", "phone", "mobil", "whatsapp", "arayın", "ulaşabilirsiniz")


def _find_phone(text: str):
    for m in _PHONE_RE.finditer(text):
        raw = m.group(0)
        area = m.group("area")
        has_prefix = bool(m.group("prefix"))
        grouped = bool(m.group("sep1"))  # a separator right after the area code
        context = _context(text, m.start(), _PHONE_CONTEXT)
        is_mobile = area[0] == "5"
        if has_prefix:
            score = 0.95
        elif context:
            score = 0.9
        elif is_mobile and grouped:
            score = 0.8
        elif is_mobile:
            score = 0.45  # a bare 10-digit number starting with 5
        else:
            continue  # bare landline numbers without any hint are too ambiguous
        yield Entity(PHONE, m.start(), m.end(), raw, score)


_EMAIL_RE = re.compile(r"(?<![\w.+-])[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")


def _find_email(text: str):
    for m in _EMAIL_RE.finditer(text):
        yield Entity(EMAIL, m.start(), m.end(), m.group(0), 0.97)


# Province code 01-81, 1-3 letters (no Ç, Ğ, İ, Ö, Ş, Ü, Q, W, X), 2-4 digits.
_PLATE_RE = re.compile(
    r"(?<![\w])(?P<prov>0[1-9]|[1-7]\d|8[01]) ?(?P<letters>[A-PR-VYZ]{1,3}) ?(?P<num>\d{2,4})(?![\w])"
)
_PLATE_CONTEXT = ("plaka", "araç", "arac", "aracın", "plate", "vehicle", "otomobil")


def _plate_shape_ok(letters: str, num: str) -> bool:
    if len(letters) == 1:
        return len(num) == 4
    if len(letters) == 2:
        return len(num) in (3, 4)
    return len(num) in (2, 3)


def _find_plate(text: str):
    for m in _PLATE_RE.finditer(text):
        if not _plate_shape_ok(m.group("letters"), m.group("num")):
            continue
        spaced = " " in m.group(0)
        if _context(text, m.start(), _PLATE_CONTEXT):
            score = 0.95
        elif spaced:
            score = 0.7
        else:
            score = 0.5
        yield Entity(PLATE, m.start(), m.end(), m.group(0), score)


_UPPER = "A-ZÇĞİÖŞÜ"
_LOWER = "a-zçğıöşü"
_NAME_WORD = rf"[{_UPPER}][{_LOWER}]+"
_WORD_RE = re.compile(rf"(?<![\w]){_NAME_WORD}")
_PERSON_RE = re.compile(rf"({_NAME_WORD})((?:\s+{_NAME_WORD}){{1,2}})(?![\w])")
_HONORIFIC_RE = re.compile(rf"(?:Sayın|Sn\.|Bay|Bayan|Dr\.|Av\.)\s+({_NAME_WORD}(?:\s+{_NAME_WORD}){{0,2}})")

# Words that make the capitalized words before them an organization or a place
# ("Deniz Holding", "Lale Mahallesi"). Words that are also common surnames stay out.
_NOT_SURNAMES = frozenset("""
    Holding Grup Grubu Sanayi Ticaret Limited Anonim Şirket Şirketi Şirketler Şirketleri
    Bankası Sigorta Vakfı Derneği Kooperatifi Belediyesi Üniversitesi Lisesi Okulu İlkokulu Ortaokulu
    Hastanesi Eczanesi Oteli Restoranı Mağazası Market Marketi
    Mahallesi Caddesi Sokağı Sokak Bulvarı Meydanı Sitesi Apartmanı Parkı Köprüsü
""".split())


def _name_end(text: str, start: int, end: int) -> int | None:
    """Cut a name candidate before an organization or place word.

    Two name words in front of it are still masked ("Ayşe Yılmaz Holding" ->
    "Ayşe Yılmaz"); with fewer the candidate is dropped (None).
    """
    words = list(_WORD_RE.finditer(text, start, end))
    for i, word in enumerate(words):
        if word.group(0) in _NOT_SURNAMES:
            return words[i - 1].end() if i >= 2 else None
    return end


def _find_person(text: str):
    # Every capitalized word is tried as a first name, so that a capitalized word in
    # front ("Kiracı Ayşe Yılmaz") does not hide the name that follows it.
    for word in _WORD_RE.finditer(text):
        if word.group(0) in FIRST_NAMES:
            m = _PERSON_RE.match(text, word.start())
            end = _name_end(text, m.start(), m.end()) if m else None
            if end is not None:
                yield Entity(PERSON, m.start(), end, text[m.start():end], 0.6)
    for m in _HONORIFIC_RE.finditer(text):
        end = _name_end(text, m.start(1), m.end(1))
        if end is not None:
            yield Entity(PERSON, m.start(1), end, text[m.start(1):end], 0.55)


# --------------------------------------------------------------------------- address

# Street markers (case-insensitive, Turkish letters, optional trailing dot).
_ADDR_MARKER = (
    r"(?i:Mahallesi|Mah|Mh|Caddesi|Cad|Cd|Sokağı|Sokak|Sok|Sk|Bulvarı|Blv|Bulv|Meydanı|Sitesi|Apartmanı|Apt)\.?"
)
# A street part: 1-3 capitalized words (or numbers like "1453." and "II.") before the marker.
_ADDR_WORD = rf"[{_UPPER}ÂÎÛ][{_LOWER}âîû]*"
_ADDR_DIGITS = r"(?:\d{1,4}|[IVX]{1,5})\."
_ADDR_STREET_PART = rf"(?:{_ADDR_WORD}|{_ADDR_DIGITS})(?:\s+(?:{_ADDR_WORD}|{_ADDR_DIGITS})){{0,2}}\s+{_ADDR_MARKER}"
# At most four street parts: an unbounded repeat made matching quadratic on long marker-only texts.
_ADDR_STREET = rf"(?:{_ADDR_STREET_PART})(?:(?:\s*,\s*|\s+)(?:{_ADDR_STREET_PART})){{0,3}}"
# Number part: "No:12", "No: 12/3", "No.12", "No 12A", optionally with floor/apartment.
_ADDR_NO = r"(?i:No)(?::\s*|\.\s*|\s+)\d{1,5}(?:/\d{0,3}[A-Za-z]?)?[A-Za-z]?"
_ADDR_EXTRA = r"(?:[,\s]+(?i:Kat|Daire|D)\.?\s*:?\s*\d{1,3}[A-Za-z]?)"
_ADDR_NUMBER = rf"{_ADDR_NO}{_ADDR_EXTRA}*"
# Postal code: 5 digits from 01000 to 81999.
_ADDR_POSTAL = r"(?:0\d{4}|[1-7]\d{4}|8[01]\d{3})"
# District/Province: 1-3 capitalized words, joined by "/", " " or ", ".
_ADDR_PLACE = rf"{_ADDR_WORD}(?:\s*/\s*|,\s+|\s+){_ADDR_WORD}(?:\s*,\s+{_ADDR_WORD})?"

_ADDR_RE = re.compile(
    rf"(?<![\w])"
    rf"(?P<street>{_ADDR_STREET})"
    rf"(?:\s*,\s*|\s+)"
    rf"(?P<tail>{_ADDR_NUMBER}|{_ADDR_POSTAL})"
    rf"(?:{_ADDR_EXTRA})?"
    rf"(?:\s+,?\s*(?P<place>{_ADDR_PLACE}))?"
    rf"(?![\w])"
)


def _find_address(text: str):
    for m in _ADDR_RE.finditer(text):
        street_parts = len(re.findall(_ADDR_MARKER, m.group("street"), flags=re.IGNORECASE))
        tail = m.group("tail")
        if tail.startswith("No"):
            # Street part(s) + number part.
            score = 0.8 if street_parts >= 2 else 0.7
        else:
            # Street part + postal code.
            score = 0.8
        yield Entity(ADDRESS, m.start(), m.end(), m.group(0), score)


_FINDERS = {
    TCKN: _find_tckn,
    VKN: _find_vkn,
    IBAN: _find_iban,
    PHONE: _find_phone,
    EMAIL: _find_email,
    PLATE: _find_plate,
    PERSON: _find_person,
    ADDRESS: _find_address,
}


def detect_with(text: str, extra: list[Entity], types: tuple[str, ...] | None = None,
                min_score: float = 0.0) -> list[Entity]:
    """Like :func:`detect`, but ``extra`` candidates take part in the same overlap
    resolution: candidates are ranked by score, then by length, then by position."""
    if not text:
        return []
    candidates: list[Entity] = list(extra)
    for entity_type in types or ENTITY_TYPES:
        candidates.extend(e for e in _FINDERS[entity_type](text) if e.score >= min_score)
    candidates.sort(key=lambda e: (-e.score, -(e.end - e.start), e.start))
    chosen: list[Entity] = []
    for cand in candidates:
        if all(cand.end <= c.start or cand.start >= c.end for c in chosen):
            chosen.append(cand)
    chosen.sort(key=lambda e: e.start)
    return chosen


def detect(text: str, types: tuple[str, ...] | None = None, min_score: float = 0.0) -> list[Entity]:
    """Return non-overlapping entities sorted by position."""
    return detect_with(text, [], types, min_score)
