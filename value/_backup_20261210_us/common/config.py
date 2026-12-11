"""설정 로딩 (value/config.yaml + value/.env + 기존 analyze/config.yaml 의 DB 정보)"""
import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent  # .../RESTAPI/value
DATA_DIR = BASE_DIR / "data"
LOG_DIR = BASE_DIR / "logs"

load_dotenv(BASE_DIR / ".env")


def load_settings() -> dict:
    with open(BASE_DIR / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_db_config(settings: dict | None = None) -> dict:
    """DB 접속정보. 환경변수(VI_DB_*)가 있으면 우선, 없으면 analyze/config.yaml 의 database 섹션"""
    settings = settings or load_settings()
    path = Path(settings.get("database_config_path", "../analyze/config.yaml"))
    if not path.is_absolute():
        path = (BASE_DIR / path).resolve()

    db = {}
    if path.exists():
        with open(path, encoding="utf-8") as f:
            db = (yaml.safe_load(f) or {}).get("database", {}) or {}

    for key in ("host", "port", "user", "password", "database"):
        env = os.getenv(f"VI_DB_{key.upper()}")
        if env:
            db[key] = env
    db["port"] = int(db.get("port", 3306))
    db.setdefault("host", "localhost")
    db.setdefault("charset", "utf8mb4")

    missing = [k for k in ("user", "password", "database") if not db.get(k)]
    if missing:
        raise RuntimeError(f"DB 설정 누락: {missing} (확인: {path})")
    return db


def dart_api_key() -> str | None:
    return os.getenv("DART_API_KEY") or None
