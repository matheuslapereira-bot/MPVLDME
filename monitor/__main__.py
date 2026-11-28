"""Linha de comando: python -m monitor <comando>"""
from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
from pathlib import Path

from . import alerts, collector, export
from .config import DEFAULT_DB, ROOT, load_config
from .db import Database


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="monitor", description="Monitor de passagens aéreas")
    p.add_argument("--config")
    p.add_argument("--db", default=str(DEFAULT_DB))
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="faz uma rodada de pesquisa")
    r.add_argument("--force", action="store_true", help="ignora o intervalo mínimo entre pesquisas")
    r.add_argument("--trigger", default="agendado")
    r.add_argument("--no-notify", action="store_true")
    e = sub.add_parser("export", help="gera o site com data.json")
    e.add_argument("--out", default="site")
    sub.add_parser("test-alert", help="envia uma mensagem de teste para os canais configurados")
    sub.add_parser("status", help="mostra o resumo atual")
    sub.add_parser("summary", help="envia no Telegram/e-mail o resumo da pesquisa mais recente")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(args.config)
    db = Database(args.db)
    try:
        if args.cmd == "run":
            res = collector.run(cfg, db, trigger=args.trigger, force=args.force, notify=not args.no_notify)
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res["status"] != "falhou" else 2
        if args.cmd == "export":
            out = Path(args.out)
            if out.exists():
                shutil.rmtree(out)
            shutil.copytree(ROOT / "web", out)
            path = export.write(db, cfg, out)
            print(f"site gerado em {out} ({path.stat().st_size} bytes de dados)")
            return 0
        if args.cmd == "test-alert":
            text = ("<b>✅ Teste do monitor de passagens</b>\nSe você recebeu esta mensagem, os alertas estão "
                    "funcionando. Nenhum preço foi pesquisado neste teste.")
            tg = alerts.send_telegram(text, db=db) if cfg.get("alertas", {}).get("telegram", True) else "desligado"
            em = alerts.send_email("Teste do monitor de passagens", "Os alertas por e-mail estão funcionando.") \
                if cfg.get("alertas", {}).get("email") else "desligado"
            print(json.dumps({"telegram": tg, "email": em}, ensure_ascii=False))
            return 0 if "erro" not in (tg + em) else 1
        if args.cmd == "summary":
            res = alerts.build_summary(db, cfg)
            if not res:
                print("sem pesquisa para resumir")
                return 1
            html, body = res
            tg = alerts.send_telegram(html, db=db) if cfg.get("alertas", {}).get("telegram", True) else "desligado"
            em = alerts.send_email("Resumo da busca de passagens", body) if cfg.get("alertas", {}).get("email") else "desligado"
            print(body)
            print(json.dumps({"telegram": tg, "email": em}, ensure_ascii=False))
            return 0 if "erro" not in (tg + em) else 1
        if args.cmd == "status":
            data = export.build(db, cfg)
            print(json.dumps({"status": data["status"],
                              "series": {k: v["estatisticas"] | {"tendencia": v["tendencia"]["texto"]}
                                         for k, v in data["series"].items()}}, ensure_ascii=False, indent=1, default=str))
            return 0
    finally:
        db.close()
    return 1


if __name__ == "__main__":
    sys.exit(main())
