"""Gera o data.json consumido pelo painel estático."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import analysis
from .alerts import KIND_LABEL, baggage_note, describe
from .db import Database, parse_dt

CRON_MINUTE = 17  # deve bater com .github/workflows/monitor.yml


def next_scheduled(now: datetime, interval_h: int) -> datetime:
    t = now.replace(minute=CRON_MINUTE, second=0, microsecond=0)
    if t <= now:
        t += timedelta(hours=1)
    while t.hour % interval_h != 0:
        t += timedelta(hours=1)
    return t


def _row_public(r) -> dict:
    info = describe(r)
    return {
        "id": r["id"], "run_id": r["run_id"], "observado_em": r["observed_at"], "fonte": r["source"],
        "tipo": r["kind"], "tipo_nome": KIND_LABEL.get(r["kind"], r["kind"]), "itinerario": r["label"],
        "companhias": json.loads(r["airlines"]), "codigos": json.loads(r["airline_codes"]),
        "escalas_ida": r["stops_out"], "escalas_volta": r["stops_back"],
        "duracao_ida": r["duration_out"], "duracao_volta": r["duration_back"],
        "preco_total": r["price_total"], "preco_pp": r["price_pp"], "preco_mala_pp": r["price_bag_pp"],
        "moeda": r["currency"], "completo": bool(r["complete"]), "bagagem": r["baggage"],
        "bagagem_nota": baggage_note(r), "tarifa": r["fare_name"], "validado": bool(r["validated"]),
        "validacao": r["validation_note"], "vendedor": r["seller"], "link": r["booking_url"],
        "bilhetes_separados": bool(r["separate_tickets"]), "trechos": info["legs"],
        "restricoes": info["restricoes"], "riscos": info["riscos"],
    }


def _series_payload(series: dict, acfg: dict) -> dict:
    out = {}
    for k, pts in series.items():
        values = [v for _, _, v, _ in pts]
        best = pts[-1][3]
        out[k] = {
            "nome": KIND_LABEL.get(k, k),
            "pontos": [{"t": t, "v": v, "run": rid} for rid, t, v, _ in pts],
            "estatisticas": analysis.series_stats(values),
            "tendencia": analysis.classify_trend(values, int(acfg.get("janela_tendencia", 8)),
                                                 min(int(acfg.get("janela_tendencia", 8)), 6)),
            "oportunidade": analysis.opportunity(values[:-1], values[-1], int(acfg.get("min_observacoes_historico", 8)),
                                                 float(acfg.get("oportunidade_desvios", 1.5)),
                                                 float(acfg.get("excepcional_desvios", 2.5))),
            "melhor_atual": _row_public(best),
        }
    return out


def build(db: Database, cfg: dict, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    acfg = cfg.get("alertas", {})
    mcfg = cfg.get("monitoramento", {})
    rows = db.observations()
    runs = [dict(r) for r in db.conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 200")]
    last_ok = db.last_successful_run()
    last_run = runs[0] if runs else None
    interval = int(mcfg.get("intervalo_horas", 3))
    active = bool(last_run and (now - parse_dt(last_run["started_at"])).total_seconds() < interval * 2.2 * 3600)
    last_run_id = last_ok["id"] if last_ok else None
    latest = [_row_public(r) for r in rows if r["run_id"] == last_run_id]
    month = now.strftime("%Y-%m")
    insights = db.conn.execute("SELECT * FROM insights ORDER BY rowid DESC LIMIT 10").fetchall()
    return {
        "gerado_em": now.replace(microsecond=0).isoformat(),
        "config": cfg,
        "status": {
            "ativo": active,
            "ultima_execucao": last_run,
            "ultima_atualizacao": last_ok["finished_at"] if last_ok else None,
            "proxima_execucao": next_scheduled(now, interval).isoformat(),
            "buscas_serpapi_mes": db.api_calls_this_month("google_flights", month),
            "limite_serpapi_mes": int(mcfg.get("serpapi", {}).get("buscas_por_mes", 250)),
        },
        "series": _series_payload(analysis.group_runs(rows, analysis.track_of), acfg),
        "companhias": _series_payload(analysis.group_runs(rows, analysis.airline_of), acfg),
        "conexoes": _series_payload(analysis.group_runs(rows, analysis.connection_of), acfg),
        "ultima_pesquisa": sorted(latest, key=lambda r: r["preco_mala_pp"]),
        "alertas": [dict(a) | {"data": json.loads(a["data"]), "delivery": json.loads(a["delivery"])}
                    for a in db.conn.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT 100")],
        "fontes": [dict(s) for s in db.sources()],
        "execucoes": runs,
        "logs": [dict(l) for l in db.conn.execute("SELECT * FROM logs ORDER BY id DESC LIMIT 300")],
        "insights": [dict(i) | {"data": json.loads(i["data"])} for i in insights],
    }


def write(db: Database, cfg: dict, out_dir: str | Path) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "data.json"
    path.write_text(json.dumps(build(db, cfg), ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return path
