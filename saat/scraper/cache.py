"""Bellek içi, süreli ve boyut sınırlı LRU önbellek. Bellek sızıntısını önlemek için hem
kayıt sayısı hem toplam bayt sınırlıdır; süresi dolan kayıt okunurken atılır."""
import time
from collections import OrderedDict
from typing import Callable


class TTLCache:
    def __init__(self, ttl: float, max_entries: int, max_bytes: int,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl, self.max_entries, self.max_bytes = ttl, max_entries, max_bytes
        self._clock = clock
        self._data: "OrderedDict[str, tuple[float, str, int]]" = OrderedDict()
        self.bytes = 0
        self.hits = self.misses = self.evictions = 0

    def __len__(self) -> int:
        return len(self._data)

    def get(self, key: str) -> str | None:
        item = self._data.get(key)
        if item is None:
            self.misses += 1
            return None
        stored_at, value, size = item
        if self._clock() - stored_at > self.ttl:
            self._remove(key)
            self.misses += 1
            return None
        self._data.move_to_end(key)
        self.hits += 1
        return value

    def put(self, key: str, value: str) -> None:
        size = len(value) * (1 if value.isascii() else 4)  # Yaklaşık bellek; ASCII olmayanda üst sınır
        if size > self.max_bytes or self.max_entries <= 0:
            return
        if key in self._data:
            self._remove(key)
        self._data[key] = (self._clock(), value, size)
        self.bytes += size
        while len(self._data) > self.max_entries or self.bytes > self.max_bytes:
            oldest = next(iter(self._data))
            self._remove(oldest)
            self.evictions += 1

    def _remove(self, key: str) -> None:
        _, _, size = self._data.pop(key)
        self.bytes -= size

    def clear(self) -> None:
        self._data.clear()
        self.bytes = 0
