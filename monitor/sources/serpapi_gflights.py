"""Google Flights via SerpApi (https://serpapi.com/google-flights-api).

Fluxo multidestinos (type=3):
  1. busca inicial -> opções do 1º trecho, cada uma com o menor preço total da viagem e um departure_token;
  2. departure_token -> opções do 2º trecho, com preço total e booking_token;
  3. booking_token -> opções de compra no vendedor (companhia ou agência), com tarifa, bagagem e preço final.
Cada chamada consome 1 busca do plano (buscas em cache não contam).
"""
from __future__ import annotations

import json
import re

from ..models import BAG_EXTRA, BAG_INCLUDED, BAG_UNKNOWN, Itinerary, Leg, Segment
from .base import AIRLINE_SITES, Budget, SourceError, request_json

ENDPOINT = "https://serpapi.com/search"
CLASS_MAP = {"economy": 1, "premium_economy": 2, "business": 3, "first": 4}
STOPS_MAP = {0: 1, 1: 2, 2: 3}  # 0 escalas -> só diretos; 1 -> até 1; 2 -> até 2

SEPARATE_RISKS = [
    "Bilhetes separados: se o primeiro voo atrasar, a companhia do segundo não tem obrigação de reacomodar.",
    "Bagagem pode precisar ser retirada e despachada de novo na conexão.",
    "Alterações e cancelamentos precisam ser feitos em cada bilhete separadamente.",
]

RESTRICTION_WORDS = ("non-refundable", "nonrefundable", "change fee", "no changes", "not refundable",
                     "no refund", "restrict", "basic economy", "no seat selection", "fee for")


class SerpApiGoogleFlights:
    name = "google_flights"

    def __init__(self, api_key: str, cfg: dict, session=None):
        if not api_key:
            raise SourceError("SERPAPI_KEY não configurada")
        self.key = api_key
        self.cfg = cfg
        self.trip = cfg["viagem"]
        self.prefs = cfg.get("preferencias", {})
        self.scfg = cfg.get("monitoramento", {}).get("serpapi", {})
        self.session = session
        self.calls = 0
        self.insights: dict = {}
        self.errors: list[str] = []
        self.prefer_separate = False

    # ------------------------------------------------------------------
    def _base_params(self) -> dict:
        params = {
            "engine": "google_flights",
            "api_key": self.key,
            "adults": int(self.trip.get("adultos", 1)),
            "currency": self.trip.get("moeda", "BRL"),
            "hl": "en",  # textos em inglês são mais fáceis de interpretar (bagagem, restrições)
            "gl": "br",
            "travel_class": CLASS_MAP.get(self.trip.get("cabine", "economy"), 1),
        }
        max_stops = self.prefs.get("max_escalas")
        if max_stops is not None and int(max_stops) in STOPS_MAP:
            params["stops"] = STOPS_MAP[int(max_stops)]
        return params

    def _call(self, budget: Budget, params: dict) -> dict | None:
        if not budget.take():
            return None
        self.calls += 1
        data = request_json("GET", ENDPOINT, session=self.session, params=params)
        if data.get("error"):
            # "Google hasn't returned any results" não é falha da fonte
            if "hasn't returned any results" in data["error"]:
                return {}
            raise SourceError(f"SerpApi: {data['error']}")
        return data

    def _price_scope(self, price: float) -> float:
        """Garante preço total para o grupo."""
        if self.scfg.get("preco_e_total_do_grupo", True):
            return float(price)
        return float(price) * int(self.trip.get("adultos", 1))

    # ------------------------------------------------------------------
    def plan(self, available: int) -> dict:
        """Divide as chamadas da execução: ida (1) > volta (k) > vendedor (m) > bilhetes separados (2)."""
        k_max = int(self.scfg.get("opcoes_de_ida_detalhadas", 3))
        m_max = int(self.scfg.get("validar_com_vendedor", 2))
        sep_on = bool(self.trip.get("pesquisar_bilhetes_separados", True)) and len(self.trip["trechos"]) >= 2
        a = available - 1
        k = m = 0
        sep = False
        if sep_on and self.prefer_separate and a >= 2:
            sep, a = True, a - 2
        if a >= 1 and k_max:
            k, a = 1, a - 1
        if a >= 1 and m_max:
            m, a = 1, a - 1
        if sep_on and not sep and a >= 2:
            sep, a = True, a - 2
        extra = min(k_max - k, max(a, 0)); k += extra; a -= extra
        extra = min(m_max - m, max(a, 0), k); m += extra
        return {"k": k, "m": m, "separados": sep}

    def search(self, budget: Budget) -> list[Itinerary]:
        if budget.remaining < 1:
            raise SourceError("saldo mensal de buscas da SerpApi esgotado")
        results: list[Itinerary] = []
        legs = self.trip["trechos"]
        if len(legs) >= 2:
            plan = self.plan(budget.remaining)
            reserve = 2 if plan["separados"] else 0
            results += self._search_multicity(Budget(budget.remaining - reserve, on_spend=budget.take),
                                              plan["k"], plan["m"])
            if plan["separados"]:
                results += self._search_separate(budget)
        else:
            results += self._search_oneway(budget, legs[0], "ida")
        return results

    def _search_multicity(self, budget: Budget, k: int, m: int) -> list[Itinerary]:
        legs = self.trip["trechos"]
        mc = [{"departure_id": l["origem"], "arrival_id": l["destino"], "date": str(l["data"])} for l in legs]
        params = self._base_params() | {"type": 3, "multi_city_json": json.dumps(mc)}
        data = self._call(budget, params)
        if data is None:
            return []
        gf_url = (data.get("search_metadata") or {}).get("google_flights_url")
        if data.get("price_insights"):
            self.insights["multidestinos"] = data["price_insights"]

        first_options = _options(data)
        out: list[Itinerary] = []
        for opt in first_options:
            leg = _parse_leg(opt)
            if not self._leg_ok(leg):
                continue
            out.append(Itinerary(
                source=self.name, kind="multidestinos", legs=[leg],
                price_total=self._price_scope(opt["price"]), currency=self.trip.get("moeda", "BRL"),
                passengers=int(self.trip.get("adultos", 1)), complete=False,
                booking_url=gf_url,
                validation_note="Menor preço total com esta ida no Google Flights; volta ainda não detalhada",
                extra={"departure_token": opt.get("departure_token")},
            ))

        # 2º trecho para as idas mais baratas
        complete: list[Itinerary] = []
        for first in sorted(out, key=lambda i: i.price_total)[:k]:
            token = first.extra.get("departure_token")
            if not token:
                continue
            try:
                d2 = self._call(budget, params | {"departure_token": token})
            except SourceError as exc:
                self.errors.append(f"volta: {exc}")
                continue
            if d2 is None:
                break
            url2 = (d2.get("search_metadata") or {}).get("google_flights_url") or gf_url
            for opt in _options(d2):
                leg2 = _parse_leg(opt)
                if not self._leg_ok(leg2):
                    continue
                complete.append(Itinerary(
                    source=self.name, kind="multidestinos", legs=[first.legs[0], leg2],
                    price_total=self._price_scope(opt["price"]), currency=first.currency,
                    passengers=first.passengers, complete=True, booking_url=url2,
                    extra={"booking_token": opt.get("booking_token")},
                ))

        # validação no vendedor para os itinerários completos mais baratos
        validated: list[Itinerary] = []
        for it in sorted(complete, key=lambda i: i.price_total)[:m]:
            token = it.extra.get("booking_token")
            if not token:
                continue
            try:
                d3 = self._call(budget, params | {"booking_token": token})
            except SourceError as exc:
                self.errors.append(f"vendedor: {exc}")
                continue
            if d3 is None:
                break
            validated += _booking_variants(it, d3, self._price_scope)
        return out + complete + validated

    def _search_separate(self, budget: Budget) -> list[Itinerary]:
        legs = self.trip["trechos"]
        if budget.remaining < 2:
            return []
        ida = self._search_oneway(budget, legs[0], "ida")
        volta = self._search_oneway(budget, legs[-1], "volta")
        out = ida + volta
        if ida and volta:
            a = min(ida, key=lambda i: i.price_total)
            b = min(volta, key=lambda i: i.price_total)
            out.append(Itinerary(
                source=self.name, kind="bilhetes_separados", legs=[a.legs[0], b.legs[0]],
                price_total=round(a.price_total + b.price_total, 2), currency=a.currency,
                passengers=a.passengers, complete=True, separate_tickets=True,
                booking_url=a.booking_url, risks=list(SEPARATE_RISKS),
                validation_note="Soma de dois bilhetes só de ida do Google Flights; não confirmado no vendedor",
                extra={"links": [a.booking_url, b.booking_url]},
            ))
        return out

    def _search_oneway(self, budget: Budget, leg: dict, kind: str) -> list[Itinerary]:
        params = self._base_params() | {
            "type": 2, "departure_id": leg["origem"], "arrival_id": leg["destino"], "outbound_date": str(leg["data"]),
        }
        try:
            data = self._call(budget, params)
        except SourceError as exc:
            self.errors.append(f"{kind}: {exc}")
            return []
        if not data:
            return []
        url = (data.get("search_metadata") or {}).get("google_flights_url")
        if data.get("price_insights"):
            self.insights[kind] = data["price_insights"]
        out = []
        for opt in _options(data):
            parsed = _parse_leg(opt)
            if not self._leg_ok(parsed):
                continue
            out.append(Itinerary(
                source=self.name, kind=kind, legs=[parsed], price_total=self._price_scope(opt["price"]),
                currency=self.trip.get("moeda", "BRL"), passengers=int(self.trip.get("adultos", 1)),
                complete=True, booking_url=url,
            ))
        return out

    def _leg_ok(self, leg: Leg) -> bool:
        if not leg.segments:
            return False
        max_stops = self.prefs.get("max_escalas")
        if max_stops is not None and leg.stops > int(max_stops):
            return False
        max_h = self.prefs.get("duracao_max_horas")
        if max_h and leg.duration_min and leg.duration_min > float(max_h) * 60:
            return False
        avoid = {c.upper() for c in self.prefs.get("companhias_evitar") or []}
        if avoid and any(s.airline_code.upper() in avoid for s in leg.segments):
            return False
        return True


# ----------------------------------------------------------------------
def _options(data: dict) -> list[dict]:
    opts = list(data.get("best_flights") or []) + list(data.get("other_flights") or [])
    return [o for o in opts if o.get("price") is not None and o.get("flights")]


def _parse_leg(opt: dict) -> Leg:
    segs = []
    for f in opt.get("flights") or []:
        number = (f.get("flight_number") or "").strip()
        code, _, num = number.partition(" ")
        segs.append(Segment(
            airline=f.get("airline") or "",
            airline_code=code if num else "",
            flight_number=num or number,
            origin=(f.get("departure_airport") or {}).get("id", ""),
            destination=(f.get("arrival_airport") or {}).get("id", ""),
            departure=(f.get("departure_airport") or {}).get("time", ""),
            arrival=(f.get("arrival_airport") or {}).get("time", ""),
            duration_min=f.get("duration"),
        ))
    layovers = [
        {"airport": l.get("id") or l.get("name"), "name": l.get("name"), "duration_min": l.get("duration"),
         "overnight": bool(l.get("overnight"))}
        for l in opt.get("layovers") or []
    ]
    return Leg(segments=segs, duration_min=opt.get("total_duration"), layovers=layovers)


_BAG_FREE = re.compile(r"(\d+|first|1st)?\s*(free )?checked bag[s]?\s*(included|free)|(\d+) free checked bag", re.I)
_BAG_PRICE = re.compile(r"(1st|first)\s+checked bag[^:]*:\s*([^\d]*)([\d.,]+)", re.I)


def parse_baggage(texts: list[str]) -> tuple[str, float | None, str]:
    """Retorna (situação, custo por passageiro se informado, texto original)."""
    joined = " | ".join(t for t in texts if t)
    if not joined:
        return BAG_UNKNOWN, None, ""
    low = joined.lower()
    if _BAG_FREE.search(joined) or "checked bag included" in low or "checked baggage included" in low:
        return BAG_INCLUDED, None, joined
    m = _BAG_PRICE.search(joined)
    if m:
        raw = m.group(3).replace(",", "")
        try:
            return BAG_EXTRA, float(raw), joined
        except ValueError:
            return BAG_EXTRA, None, joined
    if "checked bag" in low and ("not included" in low or "fee" in low or "no checked" in low):
        return BAG_EXTRA, None, joined
    return BAG_UNKNOWN, None, joined


def _booking_variants(base: Itinerary, data: dict, scope) -> list[Itinerary]:
    out = []
    gf_url = (data.get("search_metadata") or {}).get("google_flights_url") or base.booking_url
    for opt in data.get("booking_options") or []:
        parts = []
        if opt.get("together"):
            parts = [opt["together"]]
            separate = False
        else:
            parts = [p for p in (opt.get("departing"), opt.get("returning")) if p]
            separate = bool(opt.get("separate_tickets")) or len(parts) > 1
        if not parts or any(p.get("price") is None for p in parts):
            continue
        price = sum(float(p["price"]) for p in parts)
        texts: list[str] = []
        ext: list[str] = []
        for p in parts:
            texts += p.get("baggage_prices") or []
            ext += p.get("extensions") or []
        bag, fee_pp, bag_text = parse_baggage(texts + ext)
        restrictions = [e for e in ext if any(w in e.lower() for w in RESTRICTION_WORDS)]
        seller = " + ".join(p.get("book_with") or "?" for p in parts)
        fare = " / ".join(p.get("option_title") for p in parts if p.get("option_title")) or None
        it = Itinerary(
            source=base.source, kind=base.kind, legs=base.legs, price_total=scope(price), currency=base.currency,
            passengers=base.passengers, complete=True, baggage=bag,
            bag_fee_total=None,  # o texto do Google não diz se o valor é por trecho, por pessoa ou total: não somamos
            fare_name=fare, restrictions=restrictions, validated=True, seller=seller, booking_url=gf_url,
            validation_note=f"Preço confirmado no vendedor ({seller}) via Google Flights",
            separate_tickets=separate, risks=list(SEPARATE_RISKS) if separate else [],
            extra={"bagagem_texto": bag_text, "preco_busca": base.price_total,
                   "site_companhia": _airline_site(base)},
        )
        if abs(it.price_total - base.price_total) > 0.01 * base.price_total:
            it.validation_note += "; preço na busca era R$ " + f"{base.price_total:,.0f}".replace(",", ".")
        out.append(it)
    return out


def _airline_site(it: Itinerary) -> str | None:
    for code in it.airline_codes:
        if code in AIRLINE_SITES:
            return AIRLINE_SITES[code]
    return None
