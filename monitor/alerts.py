"""Regras de alerta, deduplicação e envio (Telegram, e-mail, painel)."""
from __future__ import annotations

import json
import logging
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from html import escape
from statistics import median

import requests

from . import analysis
from .config import secret
from .db import Database, parse_dt
from .models import BAG_EXTRA, BAG_INCLUDED

log = logging.getLogger(__name__)

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("America/Sao_Paulo")
except Exception:  # pragma: no cover
    TZ = timezone(timedelta(hours=-3))

KIND_LABEL = {
    "multidestinos": "Multidestinos CNF→AMS + Roma→CNF",
    "bilhetes_separados": "Bilhetes separados (ida + volta)",
    "ida": "Só ida CNF→AMS",
    "volta": "Só volta Roma→CNF",
}
ALERT_KINDS = ("multidestinos", "bilhetes_separados")


def brl(v: float | None) -> str:
    if v is None:
        return "—"
    return "R$ " + f"{v:,.0f}".replace(",", ".")


def local_time(iso: str) -> str:
    return parse_dt(iso).astimezone(TZ).strftime("%d/%m/%Y %H:%M")


def hours(minutes: int | None) -> str:
    if not minutes:
        return "?"
    return f"{minutes // 60}h{minutes % 60:02d}"


def describe(row) -> dict:
    data = json.loads(row["data"])
    legs = []
    for i, leg in enumerate(data["legs"]):
        lay = ", ".join(f"{l['airport']} ({hours(l.get('duration_min'))})" for l in leg.get("layovers") or [])
        segs = leg["segments"]
        legs.append({
            "sentido": "Ida" if i == 0 else "Volta",
            "rota": "→".join([segs[0]["origin"]] + [s["destination"] for s in segs]) if segs else "",
            "partida": segs[0]["departure"] if segs else "",
            "chegada": segs[-1]["arrival"] if segs else "",
            "voos": ", ".join(f"{s['airline_code']} {s['flight_number']}" for s in segs),
            "escalas": max(len(segs) - 1, 0),
            "conexoes": lay or "voo direto",
            "duracao": hours(leg.get("duration_min")),
        })
    return {"legs": legs, "restricoes": data.get("restrictions") or [], "riscos": data.get("risks") or [],
            "bagagem_texto": (data.get("extra") or {}).get("bagagem_texto")}


def baggage_note(row) -> str:
    if row["baggage"] == BAG_INCLUDED:
        return "mala despachada incluída"
    if row["baggage"] == BAG_EXTRA:
        if row["price_bag_pp"] > row["price_pp"]:
            return f"mala cobrada à parte (já somada: {brl(row['price_bag_pp'] - row['price_pp'])}/pessoa)"
        return "mala cobrada à parte, valor não informado (NÃO somado)"
    return "mala despachada não confirmada pela fonte"


# ----------------------------------------------------------------------
def evaluate(db: Database, cfg: dict, run_id: int) -> list[dict]:
    """Gera os alertas da execução (já deduplicados)."""
    acfg = cfg.get("alertas", {})
    targets = cfg.get("precos_alvo", {})
    target = float(targets.get("por_pessoa_com_mala") or 0)
    ceiling = float(targets.get("teto_por_pessoa") or 1e12)
    rows = db.observations()
    series = analysis.group_runs(rows, analysis.track_of)
    candidates: list[dict] = []

    for kind in ALERT_KINDS:
        s = series.get(kind) or []
        if not s or s[-1][0] != run_id:
            continue
        values = [v for _, _, v, _ in s]
        current, row = values[-1], s[-1][3]
        hist = values[:-1]
        prev = hist[-1] if hist else None
        base = dict(kind=kind, row=row, current=current, previous=prev)

        # 1) abaixo do preço-alvo (considera só tarifas com mala incluída ou custo da mala conhecido)
        best_bag = _best_with_bag(rows, run_id, kind)
        if target and best_bag is not None and best_bag["price_bag_pp"] <= target:
            candidates.append(base | dict(
                type="abaixo_do_alvo", row=best_bag, current=best_bag["price_bag_pp"],
                reason=f"Preço por pessoa com mala ({brl(best_bag['price_bag_pp'])}) abaixo da meta de {brl(target)}"))
        elif target and current <= target:
            candidates.append(base | dict(
                type="abaixo_do_alvo",
                reason=f"Preço por pessoa ({brl(current)}) abaixo da meta de {brl(target)}, "
                       f"mas {baggage_note(row)}: confira a mala antes de comprar"))

        if current > ceiling:
            continue

        # 2) queda significativa vs mediana das 3 pesquisas anteriores
        if len(hist) >= 3:
            ref = median(hist[-3:])
            drop = ref - current
            if drop >= float(acfg.get("queda_significativa_min_reais", 300)) and \
                    drop / ref * 100 >= float(acfg.get("queda_significativa_pct", 5)):
                candidates.append(base | dict(
                    type="queda_significativa",
                    reason=f"Caiu {drop / ref * 100:.1f}% ({brl(drop)}/pessoa) em relação à mediana das 3 pesquisas anteriores ({brl(ref)})"))

        # 3) e 4) oportunidade / excepcional pelo histórico
        opp = analysis.opportunity(hist, current, int(acfg.get("min_observacoes_historico", 8)),
                                   float(acfg.get("oportunidade_desvios", 1.5)),
                                   float(acfg.get("excepcional_desvios", 2.5)))
        if opp.get("nivel") == "excepcional":
            candidates.append(base | dict(type="tarifa_excepcional", reason="Tarifa excepcionalmente baixa: " + opp["motivo"]))
        elif opp.get("nivel") == "oportunidade":
            candidates.append(base | dict(type="oportunidade", reason="Oportunidade de compra: " + opp["motivo"]))

        # 5) tendência consistente de queda
        tr = analysis.classify_trend(values, int(acfg.get("janela_tendencia", 8)),
                                     min(int(acfg.get("janela_tendencia", 8)), 6))
        if tr["status"] == "queda":
            candidates.append(base | dict(type="tendencia_queda", reason=tr["texto"] + f" (p={tr['p_valor']})"))

    alerts = []
    for c in candidates:
        a = _dedupe_and_store(db, cfg, run_id, c)
        if a:
            alerts.append(a)
    alerts += _stale_sources(db, cfg, run_id)
    return alerts


def _best_with_bag(rows, run_id, kind):
    best = None
    for r in rows:
        if r["run_id"] != run_id or r["kind"] != kind:
            continue
        ok = r["baggage"] == BAG_INCLUDED or (r["baggage"] == BAG_EXTRA and r["price_bag_pp"] > r["price_pp"])
        if ok and (best is None or r["price_bag_pp"] < best["price_bag_pp"]):
            best = r
    return best


def _dedupe_and_store(db: Database, cfg: dict, run_id: int, c: dict) -> dict | None:
    acfg = cfg.get("alertas", {})
    row = c["row"]
    scope = row["itin_key"] if c["type"] != "tendencia_queda" else "serie"
    key = f"{c['type']}:{c['kind']}:{scope}"
    last = db.last_alert(key)
    if last is not None:
        age = datetime.now(timezone.utc) - parse_dt(last["created_at"])
        cooldown = timedelta(hours=float(acfg.get("repetir_mesmo_alerta_apos_horas", 24)))
        further = last["price_pp"] and c["current"] <= last["price_pp"] * (1 - float(acfg.get("repetir_se_cair_mais_pct", 2)) / 100)
        if age < cooldown and not further:
            log.info("Alerta repetido suprimido: %s", key)
            return None
    title, body, payload = _render(c)
    alert_id = db.add_alert(run_id, c["type"], key, row["itin_key"], c["current"], title, body, payload)
    return {"id": alert_id, "title": title, "body": body, "html": payload["html"], "type": c["type"]}


TYPE_TITLE = {
    "abaixo_do_alvo": "🎯 Abaixo do preço-alvo",
    "queda_significativa": "📉 Queda significativa",
    "oportunidade": "💡 Oportunidade de compra",
    "tarifa_excepcional": "🔥 Tarifa excepcionalmente baixa",
    "tendencia_queda": "📉 Tendência de queda",
    "fonte_desatualizada": "⚠️ Fonte sem dados atualizados",
}


def _render(c: dict) -> tuple[str, str, dict]:
    row = c["row"]
    info = describe(row)
    prev = c.get("previous")
    var = (c["current"] - prev) / prev * 100 if prev else None
    airlines = ", ".join(json.loads(row["airlines"]))
    title = f"{TYPE_TITLE[c['type']]}: {brl(c['current'])}/pessoa · {airlines}"
    lines = [
        f"Trecho: {KIND_LABEL.get(row['kind'], row['kind'])}",
        f"Companhia: {airlines}" + (f" · tarifa {row['fare_name']}" if row["fare_name"] else ""),
        f"Preço encontrado: {brl(c['current'])}/pessoa ({brl(row['price_total'])} total, {baggage_note(row)})",
        f"Preço anterior: {brl(prev)}/pessoa" + (f" · variação {var:+.1f}%" if var is not None else ""),
    ]
    for leg in info["legs"]:
        lines.append(f"{leg['sentido']}: {leg['rota']} · {leg['partida']} → {leg['chegada']} · "
                     f"{leg['escalas']} escala(s): {leg['conexoes']} · {leg['duracao']}")
    if not row["complete"]:
        lines.append("Volta ainda não detalhada: é o menor preço total com esta ida")
    lines.append(f"Consulta: {local_time(row['observed_at'])} (horário de Brasília) · fonte {row['source']}")
    lines.append(("✅ " if row["validated"] else "⚠️ ") + (row["validation_note"] or ""))
    for r in info["restricoes"]:
        lines.append(f"Restrição: {r}")
    for r in info["riscos"]:
        lines.append(f"Risco: {r}")
    lines.append(f"Por quê: {c['reason']}")
    if row["booking_url"]:
        lines.append(f"Link: {row['booking_url']}")
    body = "\n".join(lines)
    html = f"<b>{escape(title)}</b>\n" + "\n".join(escape(l) for l in lines[:-1]) + (
        f'\n<a href="{escape(row["booking_url"])}">Abrir a passagem</a>' if row["booking_url"] else "")
    return title, body, {"html": html, "reason": c["reason"], "previous": prev, "variation_pct": var,
                         "kind": row["kind"], "info": info}


def _stale_sources(db: Database, cfg: dict, run_id: int) -> list[dict]:
    limit = float(cfg.get("monitoramento", {}).get("fonte_desatualizada_horas", 9))
    out = []
    for s in db.sources():
        ref = s["last_success"] or None
        if s["stale_notified"]:
            continue
        if ref is None:
            if s["consecutive_failures"] < 3:
                continue
            age_h = None
        else:
            age_h = (datetime.now(timezone.utc) - parse_dt(ref)).total_seconds() / 3600
            if age_h < limit:
                continue
        title = f"{TYPE_TITLE['fonte_desatualizada']}: {s['source']}"
        body = (f"A fonte {s['source']} está sem dados novos "
                + (f"há {age_h:.0f}h" if age_h is not None else "desde o início")
                + f" ({s['consecutive_failures']} falhas seguidas).\nÚltimo erro: {s['last_error']}\n"
                "O monitoramento das outras fontes continua.")
        aid = db.add_alert(run_id, "fonte_desatualizada", f"fonte:{s['source']}", None, None, title, body,
                           {"html": f"<b>{escape(title)}</b>\n{escape(body)}"})
        db.mark_stale_notified(s["source"])
        out.append({"id": aid, "title": title, "body": body, "html": f"<b>{escape(title)}</b>\n{escape(body)}",
                    "type": "fonte_desatualizada"})
    return out


# ----------------------------------------------------------------------
def telegram_chat_id(db: Database | None = None, session=None) -> str | None:
    """Usa TELEGRAM_CHAT_ID; se não existir, descobre o chat de quem mandou mensagem ao bot e guarda no banco."""
    chat = secret("TELEGRAM_CHAT_ID") or (db.get_setting("telegram_chat_id") if db else None)
    token = secret("TELEGRAM_BOT_TOKEN")
    if chat or not token:
        return chat
    sess = session or requests
    try:
        resp = sess.post(f"https://api.telegram.org/bot{token}/getUpdates", timeout=30, json={"limit": 100})
        updates = resp.json().get("result") or []
    except Exception as exc:  # noqa: BLE001
        log.warning("Não foi possível consultar o Telegram: %s", exc)
        return None
    for upd in reversed(updates):
        msg = upd.get("message") or upd.get("my_chat_member") or upd.get("channel_post") or {}
        cid = (msg.get("chat") or {}).get("id")
        if cid is not None:
            if db:
                db.set_setting("telegram_chat_id", str(cid))
                db.log("info", "Chat do Telegram identificado automaticamente")
            return str(cid)
    return None


def send_telegram(text_html: str, session=None, db: Database | None = None) -> str:
    token = secret("TELEGRAM_BOT_TOKEN")
    if not token:
        return "não configurado"
    chat = telegram_chat_id(db, session)
    if not chat:
        return "sem chat: mande /start para o bot no Telegram"
    sess = session or requests
    resp = sess.post(f"https://api.telegram.org/bot{token}/sendMessage", timeout=30, json={
        "chat_id": chat, "text": text_html[:4000], "parse_mode": "HTML", "disable_web_page_preview": True})
    if resp.status_code != 200:
        return f"erro HTTP {resp.status_code}: {resp.text[:200]}"
    return "enviado"


def send_email(subject: str, body: str) -> str:
    host, user, pw, to = secret("SMTP_HOST"), secret("SMTP_USER"), secret("SMTP_PASSWORD"), secret("EMAIL_TO")
    if not all([host, user, pw, to]):
        return "não configurado"
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    msg.set_content(body)
    port = int(secret("SMTP_PORT") or 465)
    try:
        with smtplib.SMTP_SSL(host, port, timeout=30) as s:
            s.login(user, pw)
            s.send_message(msg)
    except Exception as exc:  # noqa: BLE001
        return f"erro: {exc}"
    return "enviado"


def deliver(db: Database, cfg: dict, alerts: list[dict], session=None) -> None:
    acfg = cfg.get("alertas", {})
    for a in alerts:
        status = {"painel": "enviado"}
        if acfg.get("telegram", True):
            try:
                status["telegram"] = send_telegram(a["html"], session=session, db=db)
            except Exception as exc:  # noqa: BLE001
                status["telegram"] = f"erro: {exc}"
        if acfg.get("email", False):
            status["email"] = send_email(a["title"], a["body"])
        db.set_alert_delivery(a["id"], status)
        log.info("Alerta %s: %s", a["title"], status)


# ----------------------------------------------------------------------
def build_summary(db: Database, cfg: dict) -> tuple[str, str] | None:
    """Resumo da pesquisa mais recente (não depende de bater a meta)."""
    last = db.last_successful_run()
    if not last:
        return None
    rows = [r for r in db.observations() if r["run_id"] == last["id"]]
    if not rows:
        return None
    target = float(cfg.get("precos_alvo", {}).get("por_pessoa_com_mala") or 0)
    series = analysis.group_runs(db.observations(), analysis.track_of)
    acfg = cfg.get("alertas", {})
    lines = [f"Pesquisa de {local_time(last['started_at'])} (horário de Brasília) · {len(rows)} tarifas"]

    def best(pred):
        cand = [r for r in rows if pred(r)]
        return min(cand, key=lambda r: r["price_pp"]) if cand else None

    mc = best(lambda r: r["kind"] == "multidestinos")
    if mc:
        info = describe(mc)
        lines.append("")
        lines.append(f"✈️ Menor multidestinos: {brl(mc['price_pp'])}/pessoa ({brl(mc['price_total'])} o casal)")
        lines.append(f"{', '.join(json.loads(mc['airlines']))} · {baggage_note(mc)}")
        for leg in info["legs"]:
            lines.append(f"{leg['sentido']}: {leg['rota']} · {leg['partida']} → {leg['chegada']} · {leg['duracao']}")
    sellers = {}
    for r in rows:
        if r["validated"] and r["seller"] and (r["seller"] not in sellers or r["price_pp"] < sellers[r["seller"]]["price_pp"]):
            sellers[r["seller"]] = r
    if sellers:
        lines.append("")
        lines.append("🏷️ Confirmado no vendedor:")
        for s, r in sorted(sellers.items(), key=lambda kv: kv[1]["price_pp"])[:4]:
            lines.append(f"• {s}: {brl(r['price_pp'])}/pessoa · {baggage_note(r)}")
    sep = best(lambda r: r["kind"] == "bilhetes_separados")
    if sep:
        lines.append(f"🔀 Bilhetes separados: {brl(sep['price_pp'])}/pessoa (com riscos de conexão)")
    with_bag = [r for r in rows if r["baggage"] == BAG_INCLUDED and not r["separate_tickets"]]
    lines.append("")
    if with_bag:
        b = min(with_bag, key=lambda r: r["price_bag_pp"])
        gap = b["price_bag_pp"] - target
        lines.append(f"🎯 Meta {brl(target)}/pessoa com mala: melhor com mala {brl(b['price_bag_pp'])}"
                     + (" ✅ abaixo da meta!" if gap <= 0 else f" (faltam {brl(gap)})"))
    elif target:
        lines.append(f"🎯 Meta {brl(target)}/pessoa com mala: nenhuma tarifa com mala incluída confirmada nesta pesquisa")
    s = series.get("multidestinos") or []
    if s:
        tr = analysis.classify_trend([v for _, _, v, _ in s],
                                     int(acfg.get("janela_tendencia", 8)), min(int(acfg.get("janela_tendencia", 8)), 6))
        lines.append(f"📊 Tendência: {tr['texto']}")
    link = (mc or rows[0])["booking_url"]
    title = "🔎 Resumo da busca de passagens"
    body = "\n".join(lines)
    html = f"<b>{escape(title)}</b>\n{escape(body)}" + (f'\n<a href="{escape(link)}">Ver no Google Flights</a>' if link else "")
    return html, body
