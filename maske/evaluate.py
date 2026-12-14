"""M1 report: recall and false alarms of the recognizers on synthetic data."""

from __future__ import annotations

import time
from collections import Counter

from . import synthetic
from .recognizers import ENTITY_TYPES, Entity, detect

DEFAULT_THRESHOLD = 0.5
TARGET_TYPES = ("TCKN", "VKN", "IBAN")  # DESIGN.md: recall at least 99% (target)


def _norm(entity_type: str, value: str) -> str:
    return Entity(entity_type, 0, len(value), value, 1.0).normalized


def _hits(samples, threshold):
    expected, found, false_pos = Counter(), Counter(), Counter()
    for s in samples:
        detected = [e for e in detect(s.text) if e.score >= threshold]
        detected_keys = {(e.type, e.normalized) for e in detected}
        truth_keys = {(t, _norm(t, v)) for t, v in s.entities}
        for key in truth_keys:
            expected[key[0]] += 1
            if key in detected_keys:
                found[key[0]] += 1
        for key in detected_keys - truth_keys:
            false_pos[key[0]] += 1
    return expected, found, false_pos


def run(n: int = 2000, seed: int = 42, threshold: float = DEFAULT_THRESHOLD) -> dict:
    t0 = time.perf_counter()
    scen = synthetic.scenarios(n, seed)
    expected, found, false_pos = _hits(scen, threshold)

    unl = synthetic.unlabeled_vkn_samples(max(100, n // 10), seed + 1)
    unl_exp, unl_found, _ = _hits(unl, threshold)
    unl_exp_low, unl_found_low, _ = _hits(unl, 0.4)

    land = synthetic.landline_samples(max(100, n // 10), seed + 3)
    land_exp, land_found, _ = _hits(land, threshold)

    neg = synthetic.negatives(n, seed + 2)
    neg_alarm_samples = 0
    neg_by_type: Counter[str] = Counter()
    neg_by_type_low: Counter[str] = Counter()
    for s in neg:
        detected = detect(s.text)
        hit = [e for e in detected if e.score >= threshold]
        if hit:
            neg_alarm_samples += 1
        neg_by_type.update({e.type for e in hit})
        neg_by_type_low.update({e.type for e in detected if e.score >= 0.4})

    chars = sum(len(s.text) for s in scen)
    t_detect = time.perf_counter()
    for s in scen:
        detect(s.text)
    detect_ms_per_sample = (time.perf_counter() - t_detect) * 1000 / len(scen)

    return {
        "n": n, "seed": seed, "threshold": threshold,
        "expected": expected, "found": found, "false_pos": false_pos,
        "unlabeled_vkn": (unl_exp["VKN"], unl_found["VKN"], unl_found_low["VKN"]),
        "landline": (land_exp["PHONE"], land_found["PHONE"]),
        "negatives": len(neg), "neg_alarm_samples": neg_alarm_samples,
        "neg_by_type": neg_by_type, "neg_by_type_low": neg_by_type_low,
        "avg_chars": chars / len(scen), "detect_ms_per_sample": detect_ms_per_sample,
        "elapsed_s": time.perf_counter() - t0,
    }


def _pct(num: int, den: int) -> str:
    return f"{100 * num / den:.2f}%" if den else "—"


def report_markdown(r: dict) -> str:
    lines = [
        "# Tanıyıcı ölçüm raporu (M1)",
        "",
        f"Sentetik veri, tohum {r['seed']}, {r['n']} senaryo metni, {r['negatives']} negatif metin; "
        f"eşik {r['threshold']}. Üretmek için: `python3 -m maske evaluate --n {r['n']} "
        f"--seed {r['seed']}`.",
        "",
        "Bu sonuçlar yalnız bu sentetik sete aittir; gerçek metinlerdeki başarıyı göstermez. Tanıyıcılar ve "
        "sentetik set aynı ekip tarafından yazıldı: set, tanıyıcıların bilerek desteklediği biçimleri içerir. "
        "Bağımsız ya da gerçek bir sette sonuçlar daha düşük çıkabilir.",
        "",
        "## Yakalama ve yanlış alarm (senaryolar)",
        "",
        "| Tür | Beklenen | Yakalanan | Yakalama oranı | Hedef | Senaryolarda fazladan bulunan |",
        "| --- | ---: | ---: | ---: | --- | ---: |",
    ]
    for t in ENTITY_TYPES:
        exp, got, fp = r["expected"][t], r["found"][t], r["false_pos"][t]
        target = "≥ %99 (hedef)" if t in ("TCKN", "VKN", "IBAN") else "—"
        lines.append(f"| {t} | {exp} | {got} | {_pct(got, exp)} | {target} | {fp} |")
    ue, uf, uf_low = r["unlabeled_vkn"]
    le, lf = r["landline"]
    lines += [
        "",
        "## Zor durumlar",
        "",
        "| Durum | Örnek | Eşik 0,5'te yakalanan | Not |",
        "| --- | ---: | ---: | --- |",
        f"| Etiketsiz VKN (yanında \"vergi\", \"VKN\" yok) | {ue} | {uf} ({_pct(uf, ue)}) | "
        f"Eşik 0,4'te {uf_low} ({_pct(uf_low, ue)}); rastgele 10 haneli sayıların yaklaşık onda biri de geçerli VKN'dir |",
        f"| Sabit hat (0 ile başlayan) | {le} | {lf} ({_pct(lf, le)}) | Öneksiz sabit hat bilerek yakalanmaz |",
        "",
        "## Negatif metinler",
        "",
        f"Kişisel veri içermeyen {r['negatives']} metnin {r['neg_alarm_samples']} tanesinde "
        f"({_pct(r['neg_alarm_samples'], r['negatives'])}) eşik {r['threshold']}'te en az bir alarm oluştu.",
        "",
        "| Tür | Alarm veren negatif metin (eşik 0,5) | Eşik 0,4 |",
        "| --- | ---: | ---: |",
    ]
    for t in ENTITY_TYPES:
        lines.append(f"| {t} | {r['neg_by_type'][t]} | {r['neg_by_type_low'][t]} |")
    lines += [
        "",
        "Negatif sette rastgele 11 haneli takip numaraları (yaklaşık %1'i TCKN kontrol hanesini tutar), rastgele "
        "10 haneli ürün kodları ve rastgele TR + 24 haneli referanslar (yaklaşık %1'i IBAN kontrolünü tutar) "
        "bilerek vardır: bunlar kontrol hanesiyle ayırt edilemez.",
        "",
        "## Hız",
        "",
        f"Ortalama metin uzunluğu {r['avg_chars']:.0f} karakter; tanıma süresi metin başına "
        f"{r['detect_ms_per_sample']:.3f} ms (bu makinede, tek iş parçacığı).",
        "",
    ]
    return "\n".join(lines)
