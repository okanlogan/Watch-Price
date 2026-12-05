"""Ağ katmanının hata türleri. Üst katman yalnızca bunları yakalar."""


class FetchError(Exception):
    """İstek sonuçsuz kaldı; o sayfa atlanır."""


class Blocked(FetchError):
    """Site erişimi reddetti (401/403/429, robots.txt okunamadı, aşırı Crawl-delay).

    Bu aramada o siteye başka istek atılmaz. Engel aşılmaya çalışılmaz.
    """


class RobotsDenied(FetchError):
    """robots.txt bu adrese izin vermiyor."""


class TransportError(FetchError):
    """Bağlantı kurulamadı, koptu, zaman aşımı veya bozuk HTTP yanıtı. Yeniden denenebilir."""


class ResponseTooLarge(FetchError):
    """Yanıt gövdesi izin verilen boyutu aştı. Yeniden denenmez."""


class LiveNetworkDisabled(RuntimeError):
    """MOCK_SCRAPER=true iken yerel olmayan bir adrese istek denendi.

    Bilerek `FetchError` değildir: sessizce "sayfa atlandı" sayılmaz, testi/CI'ı yüksek sesle düşürür.
    """
