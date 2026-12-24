"""Reversible masking with placeholders such as <TCKN_1>.

A Masker lives for one request. The same value gets the same placeholder across all
messages of the request. The mapping is held in memory only and is dropped with the
Masker when the request ends.
"""

from __future__ import annotations

import re
from collections import Counter

from .recognizers import ENTITY_TYPES, Entity, detect, detect_with

_TYPES_ALT = "|".join(ENTITY_TYPES)
_LONGEST_TYPE = max(len(t) for t in ENTITY_TYPES)
# Models sometimes drop or change the brackets or the letter case; accept <X_1>, [X_1]
# and <x_1> in any case, and bare X_1 in capitals only (a bare lower-case word is ordinary text).
_PLACEHOLDER_RE = re.compile(
    rf"(?i:<\s*({_TYPES_ALT})_(\d+)\s*>)|(?i:\[\s*({_TYPES_ALT})_(\d+)\s*\])|\b({_TYPES_ALT})_(\d+)\b"
)
# Trailing text that could be the start of a placeholder split across stream chunks.
_PARTIAL_TAIL_RE = re.compile(
    rf"(?:[<\[]\s*)?[A-Za-z]{{1,{_LONGEST_TYPE}}}(?:_\d{{0,4}}\s*)?$|[<\[]\s*$"
)


def _placeholder_keys(text: str) -> set[tuple[str, str]]:
    """(type, number) of every placeholder-like text, in any accepted spelling."""
    keys = set()
    for m in _PLACEHOLDER_RE.finditer(text or ""):
        entity_type = (m.group(1) or m.group(3) or m.group(5)).upper()
        keys.add((entity_type, str(int(m.group(2) or m.group(4) or m.group(6)))))
    return keys

PLACEHOLDER_HINT = (
    "Some values in this conversation were replaced with placeholders such as <TCKN_1> or "
    "<PERSON_2> to protect personal data. Keep every placeholder exactly as written, "
    "including the angle brackets, when you refer to that value."
)


class Masker:
    def __init__(self, reserved_text: str = ""):
        # Placeholders that already occur in the input are never issued, so that
        # unmasking cannot turn user-written text into someone else's data.
        self._reserved = _placeholder_keys(reserved_text)
        self._by_value: dict[tuple[str, str], str] = {}
        self._by_placeholder: dict[str, str] = {}
        self._counters: Counter[str] = Counter()
        self.found: Counter[str] = Counter()

    def _placeholder_for(self, entity: Entity) -> str:
        key = (entity.type, entity.normalized)
        existing = self._by_value.get(key)
        if existing:
            return existing
        while True:
            self._counters[entity.type] += 1
            placeholder = f"<{entity.type}_{self._counters[entity.type]}>"
            if (entity.type, str(self._counters[entity.type])) not in self._reserved:
                break
        self._by_value[key] = placeholder
        self._by_placeholder[placeholder] = entity.text
        return placeholder

    def mask(self, text: str, entities: list[Entity]) -> str:
        if not entities:
            return text
        out: list[str] = []
        pos = 0
        for entity in sorted(entities, key=lambda e: e.start):
            out.append(text[pos:entity.start])
            out.append(self._placeholder_for(entity))
            self.found[entity.type] += 1
            pos = entity.end
        out.append(text[pos:])
        return "".join(out)

    @property
    def mapping_size(self) -> int:
        return len(self._by_placeholder)

    def unmask(self, text: str) -> str:
        if not text or not self._by_placeholder:
            return text

        def repl(m: re.Match) -> str:
            entity_type = (m.group(1) or m.group(3) or m.group(5)).upper()
            index = int(m.group(2) or m.group(4) or m.group(6))
            value = self._by_placeholder.get(f"<{entity_type}_{index}>")
            return value if value is not None else m.group(0)

        return _PLACEHOLDER_RE.sub(repl, text)

    def clear(self) -> None:
        self._by_value.clear()
        self._by_placeholder.clear()


class StreamUnmasker:
    """Unmasks a text stream whose chunks may split a placeholder."""

    def __init__(self, masker: Masker | None):
        self._masker = masker
        self._buffer = ""

    def feed(self, chunk: str) -> str:
        if self._masker is None or self._masker.mapping_size == 0:
            return chunk
        self._buffer += chunk
        m = _PARTIAL_TAIL_RE.search(self._buffer)
        if m and m.start() < len(self._buffer):
            ready, self._buffer = self._buffer[:m.start()], self._buffer[m.start():]
        else:
            ready, self._buffer = self._buffer, ""
        return self._masker.unmask(ready)

    def flush(self) -> str:
        if self._masker is None:
            return ""
        rest, self._buffer = self._buffer, ""
        return self._masker.unmask(rest)


def mask_for_log(text: str, min_score: float = 0.5, extra: list[Entity] | None = None) -> str:
    """Mask every entity found, regardless of policy. Used before anything is stored.

    ``extra`` holds candidates from extension recognizers; they take part in the same overlap resolution.
    """
    if not text:
        return text
    masker = Masker(reserved_text=text)
    candidates = [e for e in (extra or []) if e.score >= min_score]
    return masker.mask(text, detect_with(text, candidates, min_score=min_score))
