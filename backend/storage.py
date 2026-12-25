"""
Файловое хранилище (локальное, read/write на диск).

  data/user_profile.json        — профиль пользователя (read-only на Итерации 1)
  data/sessions/{id}.json       — лог сессии

Путь к data/ берётся из env DATA_DIR, по умолчанию — папка data/ в корне проекта.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

# Корень проекта = родитель папки backend/
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR", str(_PROJECT_ROOT / "data"))).resolve()
PROFILE_PATH = DATA_DIR / "user_profile.json"
SESSIONS_DIR = DATA_DIR / "sessions"

SESSIONS_DIR.mkdir(parents=True, exist_ok=True)


def read_profile() -> Dict[str, Any]:
    if not PROFILE_PATH.exists():
        return {}
    return json.loads(PROFILE_PATH.read_text(encoding="utf-8"))


def create_session(
    *,
    session_id: Optional[str] = None,
    raw_query: str,
    initial_extraction: Dict[str, Any],
    calibration_schema: Dict[str, Any],
) -> Dict[str, Any]:
    sid = session_id or uuid.uuid4().hex
    created_at = datetime.now(timezone.utc).isoformat()
    session = {
        "session_id": sid,
        "created_at": created_at,
        "raw_query": raw_query,
        "initial_extraction": initial_extraction,
        "calibration_schema": calibration_schema,
        "calibration_answers": None,
        "final_context_payload": None,
    }
    _write_session(session)
    return session


def get_session(session_id: str) -> Optional[Dict[str, Any]]:
    path = SESSIONS_DIR / f"{session_id}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def save_session(session: Dict[str, Any]) -> Dict[str, Any]:
    _write_session(session)
    return session


def _write_session(session: Dict[str, Any]) -> None:
    path = SESSIONS_DIR / f"{session['session_id']}.json"
    path.write_text(
        json.dumps(session, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
