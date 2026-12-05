"""Kullanıcının yazdığı saati çözümler: marka, model sözcükleri, model kodu. Saf fonksiyonlar."""
import re
from dataclasses import dataclass

from . import fuzzy
from .references import BRAND_ALIASES, KNOWN_BRANDS, brand_key
from .textnorm import compact, fold

FILLER = {"saat", "saati", "saatler", "kol", "kolsaati", "fiyat", "fiyati", "orijinal",
          "de", "da", "ve", "the", "watch"}


def is_code(word: str) -> bool:
    """`swr049`, `ga2100`, `l37823987` gibi model kodları; `tank`, `prx` değil."""
    return bool(re.search(r"\d", word)) and (bool(re.search(r"[a-z]", word)) or len(word) >= 5)


@dataclass
class ParsedQuery:
    raw: str
    key: str
    brand: str | None
    words: list[str]  # Modeli anlatan sözcükler
    corrected: str | None = None  # "Casip" -> "Casio" gibi düzeltmeler

    @property
    def codes(self) -> list[str]:
        return [word for word in self.words if is_code(word)]

    @property
    def has_code(self) -> bool:
        return bool(self.codes)

    @property
    def required(self) -> list[str]:
        """Kod varsa modeli o belirler: `Seiko Essentials SWR049` adreste `essentials` aramaz."""
        return self.codes or self.words

    @property
    def min_matches(self) -> int:
        """Uzun adlarda bir sözcük eksik olabilir: `Tank Must De Cartier Large`."""
        count = len(self.required)
        return count - 1 if count >= 3 else count

    def matches(self, text: str) -> bool:
        return sum(word in text for word in self.required) >= self.min_matches


def _split_token(token: str) -> list[str]:
    """`tank-must-de-cartier` sözcüklere ayrılır; `ga-2100rl-1adr` kod olarak tek kalır."""
    if compact(token) in KNOWN_BRANDS or compact(token) in BRAND_ALIASES:  # `g-shock`
        return [token]
    parts = [part for part in re.split(r"[-_/]", token) if part]
    return parts if all(part.isalpha() for part in parts) else [token]


def parse_query(query: str) -> ParsedQuery:
    brand, corrected, words = None, None, []
    for token in (part for raw in fold(query or "").split() for part in _split_token(raw)):
        word = compact(token)
        if not word or word in FILLER:
            continue
        if brand is None and word in KNOWN_BRANDS:
            brand = word
        elif brand is None and word in BRAND_ALIASES:
            brand = BRAND_ALIASES[word]
        elif brand is None and word.isalpha() and len(word) >= 4 and (
                match := fuzzy.best_match(word, KNOWN_BRANDS, cutoff=80)):
            brand, corrected = match, KNOWN_BRANDS[match]
        elif word not in words:
            words.append(word)
    key = (brand or "") + "".join(sorted(words))
    return ParsedQuery(raw=(query or "").strip(), key=key, brand=brand, words=words, corrected=corrected)


def brand_compatible(slug: str, brand: str | None) -> bool:
    if not brand or brand in slug:
        return True
    found = brand_key(slug)
    return found is None or found == brand


def code_closeness(code: str, text: str) -> tuple[int, float]:
    """Metinde geçen en uzun kod başlangıcı ve benzerlik. `swr049` için `seikoswr052` -> (4, ...)."""
    shared = next((size for size in range(len(code), 0, -1) if code[:size] in text), 0)
    return shared, fuzzy.partial_ratio(code, text)


def slug_label(slug: str) -> str:
    slug = re.sub(r"-(kol-saati|erkek|kadin|bayan|unisex|cocuk).*$", "", slug, flags=re.I)
    slug = re.sub(r"-\d{4,}$", "", slug)
    words = slug.split("-")
    brand = words[0].title() if words and words[0].lower() in KNOWN_BRANDS else None
    rest = "-".join(words[1:] if brand else words).upper()
    return f"{brand} {rest}".strip() if brand else rest
