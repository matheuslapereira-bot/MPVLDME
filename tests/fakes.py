"""Respostas sintéticas no formato da SerpApi/Duffel, usadas SOMENTE nos testes."""
from __future__ import annotations

import json


def seg(code, num, name, dep, arr, t1, t2, dur):
    return {"departure_airport": {"id": dep, "name": dep, "time": t1},
            "arrival_airport": {"id": arr, "name": arr, "time": t2},
            "duration": dur, "airline": name, "flight_number": f"{code} {num}"}


def option(price, segs, total, token_field=None, token=None, layovers=None):
    o = {"flights": segs, "price": price, "total_duration": total,
         "layovers": layovers if layovers is not None else [
             {"id": s["arrival_airport"]["id"], "name": s["arrival_airport"]["id"], "duration": 120} for s in segs[:-1]]}
    if token_field:
        o[token_field] = token
    return o


def leg1_options(price_base):
    return [
        option(price_base, [seg("TP", "104", "TAP Air Portugal", "CNF", "LIS", "2027-08-08 17:20", "2027-08-09 07:00", 580),
                            seg("TP", "668", "TAP Air Portugal", "LIS", "AMS", "2027-08-09 09:30", "2027-08-09 12:55", 205)],
               870, "departure_token", "dep-tp"),
        option(price_base + 600, [seg("LX", "93", "SWISS", "GRU", "ZRH", "2027-08-08 18:00", "2027-08-09 10:00", 660),
                                  seg("LX", "736", "SWISS", "ZRH", "AMS", "2027-08-09 12:00", "2027-08-09 13:30", 90)],
               1400, "departure_token", "dep-lx"),
    ]


def leg2_options(price_base):
    return [option(price_base, [seg("TP", "843", "TAP Air Portugal", "FCO", "LIS", "2027-08-27 05:55", "2027-08-27 07:55", 180),
                                seg("TP", "105", "TAP Air Portugal", "LIS", "CNF", "2027-08-27 10:30", "2027-08-27 15:50", 560)],
                   870, "booking_token", "book-tp")]


def booking_options(price_base):
    return [
        {"together": {"book_with": "TAP Air Portugal", "price": price_base, "option_title": "Discount",
                      "baggage_prices": ["1 free carry-on", "1st checked bag: R$400"],
                      "extensions": ["Non-refundable", "Change fee applies"]}},
        {"together": {"book_with": "TAP Air Portugal", "price": price_base + 1250, "option_title": "Basic",
                      "baggage_prices": ["1 free carry-on", "1 free checked bag"], "extensions": ["Change fee applies"]}},
    ]


class Resp:
    def __init__(self, status, payload):
        self.status_code = status
        self._p = payload
        self.text = json.dumps(payload)

    def json(self):
        return self._p


class FakeSerp:
    """Simula a SerpApi. price_pp define o preço por pessoa base desta rodada."""

    def __init__(self, price_total=12400.0, fail=False):
        self.price = price_total
        self.fail = fail
        self.calls = []
        self.telegram = []

    def request(self, method, url, params=None, json=None, **kw):
        self.calls.append(params or json)
        if self.fail:
            return Resp(503, {"error": "indisponível"})
        meta = {"search_metadata": {"google_flights_url": "https://www.google.com/travel/flights?tfs=fake"}}
        p = params or {}
        if "booking_token" in p:
            if "multi_city_json" not in p and "departure_id" not in p:
                return Resp(400, {"error": "Missing `departure_id` parameter."})
            return Resp(200, meta | {"booking_options": booking_options(self.price)})
        if "departure_token" in p:
            return Resp(200, meta | {"best_flights": leg2_options(self.price)})
        if p.get("type") == 3:
            return Resp(200, meta | {"best_flights": leg1_options(self.price),
                                     "price_insights": {"lowest_price": self.price, "typical_price_range": [11000, 15000]}})
        if p.get("type") == 2:
            if p["departure_id"] == "CNF":
                return Resp(200, meta | {"best_flights": [leg1_options(self.price * 0.55)[0]]})
            return Resp(200, meta | {"best_flights": [leg2_options(self.price * 0.5)[0]]})
        return Resp(400, {"error": "parâmetros inesperados"})

    def post(self, url, json=None, **kw):
        self.telegram.append(json)
        return Resp(200, {"ok": True})
