"""robots.txt yorumlayıcı (RFC 9309).

Google/RFC kuralları: kullanıcı ajanına en özgül grup seçilir; yolla eşleşen en uzun kural
kazanır, eşitlikte `Allow` kazanır; `*` herhangi bir dizi, sondaki `$` satır sonu demektir.
Standart kütüphanenin `urllib.robotparser`ı jokerleri (`/*?q=`) anlamadığı için yazıldı.
Protego bağımlılığını da kaldırır.
"""
import re
from dataclasses import dataclass, field
from functools import lru_cache
from urllib.parse import unquote, urlsplit


@dataclass
class _Group:
    agents: list[str] = field(default_factory=list)
    rules: list[tuple[bool, str]] = field(default_factory=list)  # (allow, kalıp)
    crawl_delay: float | None = None


@lru_cache(maxsize=4096)
def _compile(pattern: str) -> re.Pattern:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    regex = ".*".join(re.escape(part) for part in body.split("*"))
    return re.compile(regex + ("$" if anchored else ""))


def _normalize(path: str) -> str:
    return unquote(path)


class RobotsRules:
    def __init__(self, groups: list[_Group], sitemaps: list[str]) -> None:
        self._groups = groups
        self.sitemaps = sitemaps

    @classmethod
    def parse(cls, text: str) -> "RobotsRules":
        groups: list[_Group] = []
        sitemaps: list[str] = []
        current: _Group | None = None
        last_was_agent = False
        for raw in (text or "").splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, _, value = line.partition(":")
            key, value = key.strip().lower(), value.strip()
            if key == "user-agent":
                if current is None or not last_was_agent:
                    current = _Group()
                    groups.append(current)
                current.agents.append(value.lower())
                last_was_agent = True
                continue
            last_was_agent = False
            if key == "sitemap":
                if value:
                    sitemaps.append(value)
            elif current is None:
                continue
            elif key in ("allow", "disallow"):
                if value or key == "allow":
                    current.rules.append((key == "allow", _normalize(value)))
            elif key == "crawl-delay":
                try:
                    current.crawl_delay = float(value)
                except ValueError:
                    pass
        return cls(groups, sitemaps)

    @classmethod
    def allow_all(cls) -> "RobotsRules":
        return cls([], [])

    def _group_for(self, user_agent: str) -> _Group | None:
        token = user_agent.split("/")[0].strip().lower()
        best, best_len = None, -1
        for group in self._groups:
            for agent in group.agents:
                if agent == "*" and best_len < 0:
                    best, best_len = group, 0
                elif agent != "*" and agent and agent in token and len(agent) > best_len:
                    best, best_len = group, len(agent)
        return best

    def can_fetch(self, url: str, user_agent: str) -> bool:
        group = self._group_for(user_agent)
        if group is None:
            return True
        parts = urlsplit(url)
        path = _normalize((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
        if path == "/robots.txt":
            return True
        verdict, length = True, -1
        for allow, pattern in group.rules:
            if not pattern:
                continue
            if _compile(pattern).match(path):
                size = len(pattern)
                if size > length or (size == length and allow):
                    verdict, length = allow, size
        return verdict

    def crawl_delay(self, user_agent: str) -> float | None:
        group = self._group_for(user_agent)
        return group.crawl_delay if group else None
