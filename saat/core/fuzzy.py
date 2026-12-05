"""Bulanık eşleştirme. RapidFuzz kuruluysa onu kullanır, değilse standart kütüphaneye düşer.

Uygulama RapidFuzz olmadan da çalışır; yalnızca yazım düzeltme biraz yavaşlar.
"""
from difflib import SequenceMatcher

try:  # pragma: no cover - ortam bağımlı
    from rapidfuzz import fuzz as _fuzz, process as _process
except ImportError:  # pragma: no cover
    _fuzz = _process = None


def ratio(a: str, b: str) -> float:
    if _fuzz:
        return _fuzz.ratio(a, b)
    return SequenceMatcher(None, a, b).ratio() * 100


def partial_ratio(short: str, long: str) -> float:
    """Kısa metnin uzun metin içindeki en iyi pencereyle benzerliği (0-100)."""
    if _fuzz:
        return _fuzz.partial_ratio(short, long)
    if not short or not long:
        return 0.0
    if len(short) > len(long):
        short, long = long, short
    size = len(short)
    best = 0.0
    matcher = SequenceMatcher(None, short, "", autojunk=False)
    for start in range(0, len(long) - size + 1):
        matcher.set_seq2(long[start:start + size])
        value = matcher.ratio()
        if value > best:
            best = value
            if best == 1.0:
                break
    return best * 100


def best_match(word: str, choices, cutoff: float) -> str | None:
    if _process:
        found = _process.extractOne(word, list(choices), scorer=_fuzz.ratio, score_cutoff=cutoff)
        return found[0] if found else None
    scored = max(((ratio(word, choice), choice) for choice in choices), default=(0, None))
    return scored[1] if scored[0] >= cutoff else None
