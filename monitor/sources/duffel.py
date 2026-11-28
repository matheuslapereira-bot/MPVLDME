"""Duffel (https://duffel.com/docs/api): ofertas vendidas direto pelas companhias aéreas.

Vantagem: a oferta já é o preço final do vendedor e informa a bagagem despachada incluída e as
condições de alteração e reembolso. Exige conta Duffel em modo "live" (tokens de teste retornam a
companhia fictícia "Duffel Airways" e são recusados aqui para não gravar preços falsos).
"""
from __future__ import annotations

import re

from ..models import BAG_EXTRA, BAG_INCLUDED, BAG_UNKNOWN, Itinerary, Leg, Segment
from .base import AIRLINE_SITES, Budget, SourceError, request_json

ENDPOINT = "https://api.duffel.com/air/offer_requests"
FX_ENDPOINT = "https://api.frankfurter.app/latest"
_DUR = re.compile(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?")


def _minutes(iso: str | None) -> int | None:
    if not iso:
        return None
    m = _DUR.fullmatch(iso)
    if not m:
        return None
    d, h, mi = (int(x or 0) for x in m.groups())
    return d * 1440 + h * 60 + mi


class DuffelSource:
    name = "duffel"

    def __init__(self, token: str, cfg: dict, session=None):
        if not token:
            raise SourceError("DUFFEL_TOKEN não configurado")
        if token.startswith("duffel_test"):
            raise SourceError("token de teste da Duffel retorna voos fictícios; use um token live")
        self.token = token
        self.cfg = cfg
        self.trip = cfg["viagem"]
        self.prefs = cfg.get("preferencias", {})
        self.session = session
        self.calls = 0
        self.insights: dict = {}
        self.errors: list[str] = []
        self._fx: dict[str, float] = {}

    def _rate(self, currency: str) -> float:
        target = self.trip.get("moeda", "BRL")
        if currency == target:
            return 1.0
        if currency not in self._fx:
            data = request_json("GET", FX_ENDPOINT, session=self.session, params={"from": currency, "to": target})
            try:
                self._fx[currency] = float(data["rates"][target])
            except (KeyError, TypeError, ValueError) as exc:
                raise SourceError(f"câmbio {currency}->{target} indisponível") from exc
        return self._fx[currency]

    def search(self, budget: Budget | None = None) -> list[Itinerary]:
        slices = []
        for leg in self.trip["trechos"]:
            # Duffel aceita um aeroporto por trecho: usa o primeiro da lista
            slices.append({"origin": leg["origem"].split(",")[0], "destination": leg["destino"].split(",")[0],
                           "departure_date": str(leg["data"])})
        body = {"data": {
            "slices": slices,
            "passengers": [{"type": "adult"} for _ in range(int(self.trip.get("adultos", 1)))],
            "cabin_class": self.trip.get("cabine", "economy"),
            "max_connections": int(self.prefs.get("max_escalas", 2)),
        }}
        self.calls += 1
        data = request_json(
            "POST", ENDPOINT, session=self.session, json=body, params={"return_offers": "true"}, timeout=120,
            headers={"Authorization": f"Bearer {self.token}", "Duffel-Version": "v2",
                     "Accept": "application/json", "Content-Type": "application/json"},
        )
        offers = (data.get("data") or {}).get("offers") or []
        return [it for it in (self._parse(o) for o in offers) if it]

    def _parse(self, offer: dict) -> Itinerary | None:
        try:
            amount = float(offer["total_amount"])
            currency = offer["total_currency"]
        except (KeyError, TypeError, ValueError):
            return None
        rate = self._rate(currency)
        legs, bags = [], []
        fare = []
        for sl in offer.get("slices") or []:
            segs = []
            for s in sl.get("segments") or []:
                carrier = s.get("marketing_carrier") or {}
                segs.append(Segment(
                    airline=carrier.get("name", ""), airline_code=carrier.get("iata_code", ""),
                    flight_number=str(s.get("marketing_carrier_flight_number", "")),
                    origin=(s.get("origin") or {}).get("iata_code", ""),
                    destination=(s.get("destination") or {}).get("iata_code", ""),
                    departure=(s.get("departing_at") or "").replace("T", " ")[:16],
                    arrival=(s.get("arriving_at") or "").replace("T", " ")[:16],
                    duration_min=_minutes(s.get("duration")),
                ))
                for p in s.get("passengers") or []:
                    checked = sum(b.get("quantity", 0) for b in p.get("baggages") or [] if b.get("type") == "checked")
                    bags.append(checked)
            layovers = []
            for a, b in zip(segs, segs[1:]):
                layovers.append({"airport": a.destination, "name": a.destination, "duration_min": None, "overnight": False})
            legs.append(Leg(segments=segs, duration_min=_minutes(sl.get("duration")), layovers=layovers))
            if sl.get("fare_brand_name"):
                fare.append(sl["fare_brand_name"])
        if not legs:
            return None
        if bags and all(b >= 1 for b in bags):
            baggage = BAG_INCLUDED
        elif bags:
            baggage = BAG_EXTRA
        else:
            baggage = BAG_UNKNOWN
        cond = offer.get("conditions") or {}
        restrictions = []
        refund = cond.get("refund_before_departure")
        change = cond.get("change_before_departure")
        if refund is not None and not refund.get("allowed"):
            restrictions.append("Não reembolsável")
        elif refund and refund.get("penalty_amount"):
            restrictions.append(f"Reembolso com multa de {refund['penalty_amount']} {refund.get('penalty_currency', '')}")
        if change is not None and not change.get("allowed"):
            restrictions.append("Não permite alteração")
        elif change and change.get("penalty_amount"):
            restrictions.append(f"Alteração com multa de {change['penalty_amount']} {change.get('penalty_currency', '')}")
        owner = offer.get("owner") or {}
        return Itinerary(
            source=self.name, kind="multidestinos" if len(legs) > 1 else "ida", legs=legs,
            price_total=round(amount * rate, 2), currency=self.trip.get("moeda", "BRL"),
            passengers=int(self.trip.get("adultos", 1)), complete=True, baggage=baggage,
            fare_name=" / ".join(dict.fromkeys(fare)) or None, restrictions=restrictions, validated=True,
            seller=owner.get("name"), booking_url=AIRLINE_SITES.get(owner.get("iata_code", "")),
            validation_note=(f"Oferta da companhia via Duffel ({amount:.2f} {currency}"
                             + (f", câmbio {rate:.4f}" if rate != 1 else "") + ")"),
            extra={"offer_id": offer.get("id"), "expires_at": offer.get("expires_at")},
        )
