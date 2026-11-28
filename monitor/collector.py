"""Executa uma rodada de pesquisa em todas as fontes configuradas."""
from __future__ import annotations

import calendar
import logging
import math
from datetime import datetime, timezone

from . import alerts
from .config import secret
from .db import Database, parse_dt
from .sources.base import Budget, SourceError
from .sources.duffel import DuffelSource
from .sources.serpapi_gflights import SerpApiGoogleFlights

log = logging.getLogger(__name__)


def serpapi_allowance(db: Database, cfg: dict, now: datetime) -> int:
    """Distribui o saldo mensal de buscas pelas execuções restantes do mês."""
    mcfg = cfg.get("monitoramento", {})
    monthly = int(mcfg.get("serpapi", {}).get("buscas_por_mes", 250))
    month = now.strftime("%Y-%m")
    remaining = monthly - db.api_calls_this_month("google_flights", month)
    if remaining <= 0:
        return 0
    interval = float(mcfg.get("intervalo_horas", 3))
    days = calendar.monthrange(now.year, now.month)[1]
    end = now.replace(day=days, hour=23, minute=59, second=59)
    hours_left = max((end - now).total_seconds() / 3600, 0)
    runs_left = max(math.ceil(hours_left / interval), 1)
    return max(remaining // runs_left, 1)


def build_sources(cfg: dict, session=None) -> tuple[list, list[str]]:
    sources, missing = [], []
    key = secret("SERPAPI_KEY")
    if key:
        sources.append(SerpApiGoogleFlights(key, cfg, session=session))
    else:
        missing.append("SERPAPI_KEY (Google Flights)")
    token = secret("DUFFEL_TOKEN")
    if token:
        try:
            sources.append(DuffelSource(token, cfg, session=session))
        except SourceError as exc:
            missing.append(f"DUFFEL_TOKEN inválido: {exc}")
    return sources, missing


def run(cfg: dict, db: Database, *, trigger: str = "agendado", force: bool = False, sources=None,
        session=None, now: datetime | None = None, notify: bool = True) -> dict:
    now = now or datetime.now(timezone.utc)
    mcfg = cfg.get("monitoramento", {})
    last = db.last_successful_run()
    if last and not force:
        age_h = (now - parse_dt(last["started_at"])).total_seconds() / 3600
        if age_h < float(mcfg.get("intervalo_minimo_horas", 2.5)):
            msg = f"Pesquisa ignorada: a última foi há {age_h:.1f}h (mínimo {mcfg.get('intervalo_minimo_horas', 2.5)}h)"
            log.info(msg)
            return {"status": "ignorada", "message": msg}

    run_id = db.start_run(trigger, now.replace(microsecond=0).isoformat())
    missing: list[str] = []
    if sources is None:
        sources, missing = build_sources(cfg, session=session)
    for m in missing:
        db.log("aviso", f"Fonte não configurada: {m}", run_id)

    month = now.strftime("%Y-%m")
    found, calls, ok_sources, failed = 0, 0, 0, []
    for src in sources:
        if src.name == "google_flights":
            budget = Budget(serpapi_allowance(db, cfg, now),
                            on_spend=lambda: db.add_api_calls("google_flights", month, 1))
            src.prefer_separate = run_id % 2 == 0
        else:
            budget = Budget(10 ** 6)
        try:
            results = src.search(budget)
        except SourceError as exc:
            calls += getattr(src, "calls", 0)
            failed.append(src.name)
            db.source_failed(src.name, str(exc))
            db.log("erro", f"{src.name}: {exc}", run_id)
            log.error("Fonte %s falhou: %s", src.name, exc)
            continue
        except Exception as exc:  # erro inesperado não derruba as outras fontes
            calls += getattr(src, "calls", 0)
            failed.append(src.name)
            db.source_failed(src.name, f"erro inesperado: {exc!r}")
            db.log("erro", f"{src.name}: erro inesperado {exc!r}", run_id)
            log.exception("Fonte %s: erro inesperado", src.name)
            continue
        calls += src.calls
        observed = now.replace(microsecond=0).isoformat()
        for it in results:
            db.add_observation(run_id, it, observed)
        found += len(results)
        for err in getattr(src, "errors", []):
            db.log("aviso", f"{src.name}: {err}", run_id)
        for k, v in (getattr(src, "insights", {}) or {}).items():
            db.add_insight(run_id, src.name, {"tipo": k, **v})
        db.source_ok(src.name)
        ok_sources += 1
        db.log("info", f"{src.name}: {len(results)} tarifas, {src.calls} chamadas", run_id)

    if not sources:
        status, msg = "falhou", "Nenhuma fonte configurada. Defina SERPAPI_KEY nos Secrets do repositório."
    elif ok_sources == 0:
        status, msg = "falhou", f"Todas as fontes falharam: {', '.join(failed)}"
    elif failed:
        status, msg = "parcial", f"Fontes com falha: {', '.join(failed)}"
    else:
        status, msg = "ok", f"{found} tarifas encontradas"

    new_alerts = []
    try:
        new_alerts = alerts.evaluate(db, cfg, run_id)
        if notify:
            alerts.deliver(db, cfg, new_alerts, session=session)
    except Exception as exc:  # noqa: BLE001
        db.log("erro", f"alertas: {exc!r}", run_id)
        log.exception("Falha ao processar alertas")
    db.finish_run(run_id, status, calls, found, msg)
    acfg = cfg.get("alertas", {})
    if notify and status != "falhou" and acfg.get("resumo", "desligado") == "cada_pesquisa":
        try:
            summary = alerts.build_summary(db, cfg)
            if summary:
                html, body = summary
                if acfg.get("telegram", True):
                    db.log("info", f"resumo telegram: {alerts.send_telegram(html, session=session, db=db)}", run_id)
                if acfg.get("email"):
                    db.log("info", f"resumo e-mail: {alerts.send_email('Resumo da busca de passagens', body)}", run_id)
        except Exception as exc:  # noqa: BLE001
            db.log("erro", f"resumo: {exc!r}", run_id)
    log.info("Execução %s: %s (%s chamadas, %s alertas)", run_id, msg, calls, len(new_alerts))
    return {"status": status, "run_id": run_id, "found": found, "calls": calls, "alerts": len(new_alerts), "message": msg}
