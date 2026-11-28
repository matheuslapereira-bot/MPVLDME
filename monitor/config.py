from __future__ import annotations

import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config.yaml"
DEFAULT_DB = ROOT / "data" / "monitor.db"


def load_config(path: str | os.PathLike | None = None) -> dict:
    path = Path(path or os.environ.get("MONITOR_CONFIG") or DEFAULT_CONFIG)
    with open(path, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh) or {}
    _validate(cfg)
    return cfg


def _validate(cfg: dict) -> None:
    trip = cfg.get("viagem") or {}
    legs = trip.get("trechos") or []
    if len(legs) < 1:
        raise ValueError("config.yaml: defina ao menos um trecho em viagem.trechos")
    for leg in legs:
        for key in ("origem", "destino", "data"):
            if not leg.get(key):
                raise ValueError(f"config.yaml: trecho sem '{key}': {leg}")
    if int(trip.get("adultos", 0)) < 1:
        raise ValueError("config.yaml: viagem.adultos deve ser >= 1")


def secret(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None
