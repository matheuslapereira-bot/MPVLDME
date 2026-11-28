from __future__ import annotations

import logging
import time

import requests

log = logging.getLogger(__name__)

AIRLINE_SITES = {
    "TP": "https://www.flytap.com/pt-br/",
    "KL": "https://www.klm.com.br/",
    "AF": "https://wwws.airfrance.com.br/",
    "LX": "https://www.swiss.com/br/pt",
    "LA": "https://www.latamairlines.com/br/pt",
    "IB": "https://www.iberia.com/br/",
    "UX": "https://www.aireuropa.com/br/pt/",
    "AZ": "https://www.ita-airways.com/pt_br",
    "LH": "https://www.lufthansa.com/br/pt/",
    "G3": "https://www.voegol.com.br/",
    "AD": "https://www.voeazul.com.br/",
    "TK": "https://www.turkishairlines.com/pt-br/",
    "EK": "https://www.emirates.com/br/portuguese/",
}


class SourceError(Exception):
    """Falha de uma fonte. Não interrompe o monitoramento das demais."""


class Budget:
    """Controla quantas chamadas pagas cada execução pode gastar."""

    def __init__(self, allowed: int, on_spend=None):
        self.allowed = max(int(allowed), 0)
        self.used = 0
        self._on_spend = on_spend

    @property
    def remaining(self) -> int:
        return self.allowed - self.used

    def take(self) -> bool:
        if self.used >= self.allowed:
            return False
        self.used += 1
        if self._on_spend:
            self._on_spend()
        return True


def request_json(method: str, url: str, *, session=None, retries: int = 3, backoff: float = 2.0,
                 timeout: float = 60, **kwargs) -> dict:
    """HTTP com novas tentativas para erros de rede, 429 e 5xx."""
    sess = session or requests
    last: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            resp = sess.request(method, url, timeout=timeout, **kwargs)
            if resp.status_code == 429 or resp.status_code >= 500:
                raise SourceError(f"HTTP {resp.status_code}: {resp.text[:200]}")
            if resp.status_code >= 400:
                # erro do cliente (chave inválida, parâmetro errado): não adianta repetir
                raise SourceError(f"HTTP {resp.status_code}: {resp.text[:300]}")
            return resp.json()
        except SourceError as exc:
            last = exc
            if "HTTP 4" in str(exc) and "HTTP 429" not in str(exc):
                raise
        except (requests.RequestException, ValueError) as exc:
            last = SourceError(f"{type(exc).__name__}: {exc}")
        if attempt < retries:
            wait = backoff ** attempt
            log.warning("Falha em %s (tentativa %s/%s): %s. Nova tentativa em %.0fs", url, attempt, retries, last, wait)
            time.sleep(wait)
    raise last or SourceError("falha desconhecida")
