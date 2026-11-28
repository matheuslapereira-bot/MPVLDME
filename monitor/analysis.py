"""Estatísticas de preço e detecção de tendências.

Tendência: teste de Mann-Kendall (não paramétrico) sobre as últimas N pesquisas, com a inclinação de
Theil-Sen para medir a intensidade. Só há "queda" ou "alta" quando o teste é significativo (p < 0,10)
E a variação acumulada na janela passa de 2%. Uma oscilação isolada não muda a classificação.

Oportunidade: preço atual comparado com o histórico anterior (z-score, com desvio mínimo de 1% da
média para não disparar em séries quase constantes).
"""
from __future__ import annotations

import math
from collections import defaultdict
from statistics import mean, median, pstdev

TREND_P = 0.10
TREND_MIN_CHANGE = 0.02


def mann_kendall(values: list[float]) -> tuple[int, float]:
    n = len(values)
    s = 0
    for i in range(n - 1):
        for j in range(i + 1, n):
            d = values[j] - values[i]
            s += (d > 0) - (d < 0)
    # variância com correção para empates
    counts: dict[float, int] = defaultdict(int)
    for v in values:
        counts[round(v, 2)] += 1
    var = (n * (n - 1) * (2 * n + 5) - sum(t * (t - 1) * (2 * t + 5) for t in counts.values())) / 18
    if var <= 0:
        return s, 1.0
    if s > 0:
        z = (s - 1) / math.sqrt(var)
    elif s < 0:
        z = (s + 1) / math.sqrt(var)
    else:
        z = 0.0
    p = math.erfc(abs(z) / math.sqrt(2))  # bicaudal
    return s, p


def theil_sen(values: list[float]) -> float:
    slopes = [(values[j] - values[i]) / (j - i) for i in range(len(values)) for j in range(i + 1, len(values))]
    return median(slopes) if slopes else 0.0


def classify_trend(values: list[float], window: int = 8, min_obs: int = 6) -> dict:
    if len(values) < min_obs:
        return {"status": "dados_insuficientes", "observacoes": len(values), "necessarias": min_obs,
                "texto": f"Poucos dados ({len(values)} de {min_obs} pesquisas) para indicar tendência"}
    w = values[-window:]
    s, p = mann_kendall(w)
    slope = theil_sen(w)
    base = median(w)
    change = slope * (len(w) - 1) / base if base else 0.0
    cv = pstdev(w) / mean(w) if mean(w) else 0.0
    if p < TREND_P and change <= -TREND_MIN_CHANGE:
        status, texto = "queda", f"Queda consistente de {abs(change)*100:.1f}% nas últimas {len(w)} pesquisas"
    elif p < TREND_P and change >= TREND_MIN_CHANGE:
        status, texto = "alta", f"Alta consistente de {change*100:.1f}% nas últimas {len(w)} pesquisas"
    elif cv < 0.02 or abs(change) < TREND_MIN_CHANGE:
        status, texto = "estavel", f"Preços estáveis nas últimas {len(w)} pesquisas (variação {cv*100:.1f}%)"
    else:
        status, texto = "oscilando", f"Preços oscilando sem direção clara nas últimas {len(w)} pesquisas"
    return {"status": status, "texto": texto, "p_valor": round(p, 4), "variacao_janela_pct": round(change * 100, 2),
            "inclinacao_por_pesquisa": round(slope, 2), "observacoes": len(values), "janela": len(w)}


def series_stats(values: list[float]) -> dict:
    if not values:
        return {}
    last = values[-1]
    prev = values[-2] if len(values) > 1 else None
    return {
        "atual": last, "anterior": prev, "minimo": min(values), "maximo": max(values),
        "media": round(mean(values), 2), "observacoes": len(values),
        "variacao_pct": round((last - prev) / prev * 100, 2) if prev else None,
    }


def opportunity(history: list[float], current: float, min_obs: int, z_opp: float, z_exc: float) -> dict:
    """history = valores ANTERIORES ao atual."""
    if len(history) < min_obs:
        return {"nivel": None, "motivo": f"histórico insuficiente ({len(history)} de {min_obs})"}
    m = mean(history)
    sd = max(pstdev(history), 0.01 * m)
    z = (current - m) / sd
    info = {"z": round(z, 2), "media": round(m, 2), "minimo_hist": min(history)}
    if (z <= -z_exc and current <= m * 0.90) or current < min(history) * 0.92:
        info |= {"nivel": "excepcional",
                 "motivo": f"{abs(z):.1f} desvios abaixo da média histórica (R$ {m:,.0f})".replace(",", ".")}
    elif z <= -z_opp and current <= m * 0.95:
        info |= {"nivel": "oportunidade",
                 "motivo": f"{(1 - current / m) * 100:.0f}% abaixo da média histórica (R$ {m:,.0f})".replace(",", ".")}
    else:
        info |= {"nivel": None, "motivo": "dentro da faixa histórica"}
    return info


# ----------------------------------------------------------------------
def group_runs(rows, key_fn, value_field: str = "price_bag_pp") -> dict[str, list[tuple[int, str, float, dict]]]:
    """Agrupa observações em séries: para cada grupo, o menor preço de cada execução."""
    best: dict[str, dict[int, dict]] = defaultdict(dict)
    for r in rows:
        k = key_fn(r)
        if not k:
            continue
        cur = best[k].get(r["run_id"])
        if cur is None or r[value_field] < cur[value_field]:
            best[k][r["run_id"]] = r
    out = {}
    for k, by_run in best.items():
        out[k] = [(rid, row["observed_at"], row[value_field], row) for rid, row in sorted(by_run.items())]
    return out


def track_of(row) -> str | None:
    return row["kind"]


def airline_of(row) -> str | None:
    import json
    if row["kind"] != "multidestinos":
        return None
    names = json.loads(row["airlines"])
    return " + ".join(names) if names else None


def connection_of(row) -> str | None:
    if row["kind"] != "multidestinos" or not row["complete"]:
        return None
    if (row["stops_out"] or 0) == 0 and (row["stops_back"] or 0) == 0:
        return "diretos"
    return "com conexões"
