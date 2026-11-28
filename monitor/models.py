from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field

# Situação da bagagem despachada
BAG_INCLUDED = "incluida"
BAG_EXTRA = "cobrada_a_parte"
BAG_UNKNOWN = "nao_informada"


@dataclass
class Segment:
    airline: str
    airline_code: str
    flight_number: str
    origin: str
    destination: str
    departure: str  # "YYYY-MM-DD HH:MM" no horário local do aeroporto
    arrival: str
    duration_min: int | None = None


@dataclass
class Leg:
    segments: list[Segment]
    duration_min: int | None
    layovers: list[dict] = field(default_factory=list)  # {"airport":..., "duration_min":..., "overnight":bool}

    @property
    def stops(self) -> int:
        return max(len(self.segments) - 1, 0)


@dataclass
class Itinerary:
    """Uma tarifa encontrada por uma fonte numa pesquisa."""

    source: str
    kind: str  # multidestinos | bilhetes_separados | ida | volta
    legs: list[Leg]
    price_total: float  # para todos os passageiros, com taxas, na moeda do config
    currency: str
    passengers: int
    complete: bool = True  # False = só a ida foi detalhada (preço "a partir de")
    baggage: str = BAG_UNKNOWN
    bag_fee_total: float | None = None  # custo conhecido da mala, se cobrada à parte
    fare_name: str | None = None
    restrictions: list[str] = field(default_factory=list)
    validated: bool = False
    validation_note: str = "Preço do buscador, não confirmado no vendedor"
    seller: str | None = None
    booking_url: str | None = None
    separate_tickets: bool = False
    risks: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)

    # ---- derivados -------------------------------------------------------
    @property
    def airlines(self) -> list[str]:
        seen: list[str] = []
        for leg in self.legs:
            for seg in leg.segments:
                if seg.airline and seg.airline not in seen:
                    seen.append(seg.airline)
        return seen

    @property
    def airline_codes(self) -> list[str]:
        seen: list[str] = []
        for leg in self.legs:
            for seg in leg.segments:
                if seg.airline_code and seg.airline_code not in seen:
                    seen.append(seg.airline_code)
        return seen

    @property
    def price_per_person(self) -> float:
        return round(self.price_total / max(self.passengers, 1), 2)

    @property
    def price_with_bag_total(self) -> float:
        """Preço total considerando mala despachada quando o custo é conhecido."""
        if self.baggage == BAG_EXTRA and self.bag_fee_total is not None:
            return round(self.price_total + self.bag_fee_total, 2)
        return self.price_total

    @property
    def price_with_bag_per_person(self) -> float:
        return round(self.price_with_bag_total / max(self.passengers, 1), 2)

    @property
    def key(self) -> str:
        """Identifica o mesmo conjunto de voos entre pesquisas."""
        parts = [self.kind, self.source, self.fare_name or ""]
        for leg in self.legs:
            for seg in leg.segments:
                parts.append(f"{seg.airline_code}{seg.flight_number}@{seg.departure[:10]}")
        return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]

    @property
    def label(self) -> str:
        legs = []
        for leg in self.legs:
            if not leg.segments:
                continue
            route = [leg.segments[0].origin] + [s.destination for s in leg.segments]
            legs.append("→".join(route))
        text = " / ".join(legs)
        if not self.complete:
            text += " (volta a escolher)"
        return text

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)
