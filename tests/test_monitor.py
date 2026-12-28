from datetime import datetime, timedelta, timezone

from fakes import FakeSerp

from monitor import analysis, collector, export
from monitor.models import BAG_EXTRA, BAG_INCLUDED
from monitor.sources.base import Budget
from monitor.sources.serpapi_gflights import SerpApiGoogleFlights, parse_baggage

T0 = datetime(2026, 12, 1, 0, 17, tzinfo=timezone.utc)


def run_at(cfg, db, sess, i, **kw):
    return collector.run(cfg, db, session=sess, now=T0 + timedelta(hours=3 * i), force=True, **kw)


# ---------- coleta -------------------------------------------------------
def test_full_multicity_flow_parses_and_validates(cfg, db):
    sess = FakeSerp(12400)
    res = run_at(cfg, db, sess, 0)
    assert res["status"] == "ok"
    rows = db.observations()
    kinds = {r["kind"] for r in rows}
    assert {"multidestinos", "ida", "volta", "bilhetes_separados"} <= kinds
    validated = [r for r in rows if r["validated"]]
    assert {r["fare_name"] for r in validated} == {"Discount", "Basic"}
    basic = next(r for r in validated if r["fare_name"] == "Basic")
    assert basic["baggage"] == BAG_INCLUDED and basic["price_pp"] == (12400 + 1250) / 2
    disc = next(r for r in validated if r["fare_name"] == "Discount")
    # mala cobrada: o valor informado é ambíguo, então não é somado e a tarifa fica marcada
    assert disc["baggage"] == BAG_EXTRA and disc["price_bag_pp"] == 12400 / 2
    assert "1st checked bag" in disc["data"]
    sep = next(r for r in rows if r["kind"] == "bilhetes_separados")
    assert sep["separate_tickets"] == 1 and "Bilhetes separados" in sep["data"]
    # registro da pesquisa
    assert db.api_calls_this_month("google_flights", "2026-12") == res["calls"]


def test_budget_plan_free_plan_only_first_leg(cfg):
    src = SerpApiGoogleFlights("k", cfg)
    assert src.plan(1) == {"k": 0, "m": 0, "separados": False}
    assert src.plan(3) == {"k": 1, "m": 1, "separados": False}
    src.prefer_separate = True
    assert src.plan(4) == {"k": 1, "m": 0, "separados": True}


def test_budget_is_respected(cfg, db):
    cfg["monitoramento"]["serpapi"]["buscas_por_mes"] = 2
    sess = FakeSerp()
    run_at(cfg, db, sess, 0)
    run_at(cfg, db, sess, 1)
    res = run_at(cfg, db, sess, 2)
    assert db.api_calls_this_month("google_flights", "2026-12") == 2
    assert res["status"] == "falhou"
    assert "esgotado" in db.sources()[0]["last_error"]


def test_duplicate_runs_are_skipped(cfg, db):
    sess = FakeSerp()
    collector.run(cfg, db, session=sess, now=datetime.now(timezone.utc))
    n = len(sess.calls)
    res = collector.run(cfg, db, session=sess, now=datetime.now(timezone.utc))
    assert res["status"] == "ignorada" and len(sess.calls) == n


def test_source_failure_is_recorded_and_flagged_stale(cfg, db):
    cfg["monitoramento"]["fonte_desatualizada_horas"] = 9
    ok = FakeSerp()
    run_at(cfg, db, ok, 0)
    bad = FakeSerp(fail=True)
    res = run_at(cfg, db, bad, 1)
    assert res["status"] == "falhou"
    st = db.sources()[0]
    assert st["consecutive_failures"] == 1 and "503" in st["last_error"]
    # força a última coleta bem-sucedida para 10h atrás -> alerta de fonte desatualizada (uma vez só)
    old = (datetime.now(timezone.utc) - timedelta(hours=10)).isoformat()
    db.conn.execute("UPDATE source_status SET last_success=?", (old,)); db.conn.commit()
    run_at(cfg, db, bad, 2)
    run_at(cfg, db, bad, 3)
    stale = db.conn.execute("SELECT * FROM alerts WHERE type='fonte_desatualizada'").fetchall()
    assert len(stale) == 1


def test_no_source_configured(cfg, db, monkeypatch):
    monkeypatch.delenv("SERPAPI_KEY")
    res = collector.run(cfg, db, force=True)
    assert res["status"] == "falhou" and "SERPAPI_KEY" in res["message"]


def test_baggage_parser():
    assert parse_baggage(["1 free carry-on", "1 free checked bag"])[0] == BAG_INCLUDED
    assert parse_baggage(["1st checked bag: R$1,200"])[:2] == (BAG_EXTRA, 1200.0)
    assert parse_baggage([])[0] == "nao_informada"


# ---------- tendências ----------------------------------------------------
def test_trend_needs_enough_data_and_ignores_single_dip():
    assert analysis.classify_trend([7000, 6900], 8, 6)["status"] == "dados_insuficientes"
    flat_with_dip = [7000, 7010, 6990, 7005, 6400, 7000, 6995, 7008]
    assert analysis.classify_trend(flat_with_dip, 8, 6)["status"] in ("estavel", "oscilando")


def test_trend_detects_consistent_fall_and_rise():
    falling = [7200, 7150, 7100, 7080, 7000, 6950, 6900, 6820]
    assert analysis.classify_trend(falling, 8, 6)["status"] == "queda"
    assert analysis.classify_trend(list(reversed(falling)), 8, 6)["status"] == "alta"


def test_opportunity_levels():
    hist = [7000, 7050, 6980, 7020, 7010, 6990, 7030, 7000]
    assert analysis.opportunity(hist, 7010, 8, 1.5, 2.5)["nivel"] is None
    assert analysis.opportunity(hist, 6600, 8, 1.5, 2.5)["nivel"] == "oportunidade"
    assert analysis.opportunity(hist, 6000, 8, 1.5, 2.5)["nivel"] == "excepcional"
    assert analysis.opportunity(hist[:3], 5000, 8, 1.5, 2.5)["nivel"] is None


# ---------- alertas -------------------------------------------------------
def test_alerts_target_drop_and_dedupe(cfg, db):
    cfg["precos_alvo"]["por_pessoa_com_mala"] = 6000
    prices = [14000, 14050, 13980, 14020, 14010, 13990, 14030, 14000, 14010]
    sess = FakeSerp()
    for i, p in enumerate(prices):
        sess.price = p
        run_at(cfg, db, sess, i)
    assert db.conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] == 0
    # queda forte: Basic com mala fica em (10500+1250)/2 = 5875 por pessoa -> abaixo do alvo
    sess.price = 10500
    run_at(cfg, db, sess, len(prices))
    types = {r["type"] for r in db.conn.execute("SELECT type FROM alerts")}
    assert {"abaixo_do_alvo", "queda_significativa", "tarifa_excepcional"} <= types
    target = db.conn.execute("SELECT * FROM alerts WHERE dedupe_key LIKE 'abaixo_do_alvo:multidestinos:%'").fetchone()
    assert "Basic" in target["body"] and "mala despachada incluída" in target["body"]
    for field in ("Trecho:", "Companhia:", "Preço anterior:", "variação", "escala", "Consulta:", "Por quê:", "Link:"):
        assert field in target["body"]
    n = db.conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
    assert sess.telegram, "Telegram deveria ter sido chamado"
    # mesmo preço de novo: não repete
    run_at(cfg, db, sess, len(prices) + 1)
    assert db.conn.execute("SELECT COUNT(*) FROM alerts WHERE dedupe_key LIKE 'abaixo_do_alvo:multidestinos:%'").fetchone()[0] == 1
    # caiu mais 3%: alerta de novo
    sess.price = 10100
    run_at(cfg, db, sess, len(prices) + 2)
    assert db.conn.execute("SELECT COUNT(*) FROM alerts WHERE dedupe_key LIKE 'abaixo_do_alvo:multidestinos:%'").fetchone()[0] == 2
    assert n >= 3


def test_target_without_bag_info_is_flagged(cfg, db):
    cfg["monitoramento"]["serpapi"]["buscas_por_mes"] = 100000
    cfg["monitoramento"]["serpapi"]["validar_com_vendedor"] = 0
    cfg["precos_alvo"]["por_pessoa_com_mala"] = 7000
    sess = FakeSerp(12000)
    run_at(cfg, db, sess, 0)
    a = db.conn.execute("SELECT * FROM alerts WHERE type='abaixo_do_alvo'").fetchone()
    assert a is not None and "confira a mala" in a["body"]


# ---------- painel --------------------------------------------------------
def test_export_payload(cfg, db):
    sess = FakeSerp()
    for i in range(3):
        sess.price = 12400 - i * 100
        run_at(cfg, db, sess, i)
    data = export.build(db, cfg)
    s = data["series"]["multidestinos"]
    assert len(s["pontos"]) == 3 and s["estatisticas"]["variacao_pct"] < 0
    assert data["ultima_pesquisa"] and data["status"]["proxima_execucao"]
    assert "TAP Air Portugal" in data["companhias"]
    assert "com conexões" in data["conexoes"]


def test_next_scheduled():
    t = export.next_scheduled(datetime(2026, 12, 1, 4, 20, tzinfo=timezone.utc), 3)
    assert (t.hour, t.minute) == (6, 17)


def test_telegram_chat_discovered_and_saved(db, monkeypatch):
    from monitor import alerts
    monkeypatch.delenv("TELEGRAM_CHAT_ID")

    class S:
        def __init__(self):
            self.sent = []

        def post(self, url, json=None, **kw):
            from fakes import Resp
            if url.endswith("getUpdates"):
                return Resp(200, {"ok": True, "result": [{"update_id": 1, "message": {"chat": {"id": 777}, "text": "/start"}}]})
            self.sent.append(json)
            return Resp(200, {"ok": True})

    s = S()
    assert alerts.send_telegram("oi", session=s, db=db) == "enviado"
    assert s.sent[0]["chat_id"] == "777" and db.get_setting("telegram_chat_id") == "777"


def test_telegram_without_chat_explains(db, monkeypatch):
    from monitor import alerts
    from fakes import Resp
    monkeypatch.delenv("TELEGRAM_CHAT_ID")

    class S:
        def post(self, url, json=None, **kw):
            return Resp(200, {"ok": True, "result": []})

    assert "/start" in alerts.send_telegram("oi", session=S(), db=db)


def test_summary_sent_each_run(cfg, db):
    cfg["alertas"]["resumo"] = "cada_pesquisa"
    sess = FakeSerp()
    run_at(cfg, db, sess, 0)
    texts = [m["text"] for m in sess.telegram]
    assert any("Resumo da busca" in t and "Menor multidestinos" in t for t in texts)
    cfg["alertas"]["resumo"] = "desligado"
    n = len(sess.telegram)
    sess.price = 12400
    run_at(cfg, db, sess, 1)
    assert not any("Resumo da busca" in m["text"] for m in sess.telegram[n:])
