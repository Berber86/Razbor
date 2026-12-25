"""
Pydantic-схемы данных для Агента 1 (Context_Gap_Analyzer) и сессий.

Они используются тремя способами:
  1. Валидация входящих/исходящих данных API.
  2. Формирование JSON-схемы, передаваемой в LLM (model_json_schema()).
  3. Документация структуры SessionContextPayload.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


# --------------------------------------------------------------------------- #
# 1. Первичный разбор (initial_extraction)
# --------------------------------------------------------------------------- #
class LinguisticMarker(BaseModel):
    marker: str = Field(..., description="Тип маркера: пассивный залог, абсолют, перекладывание ответственности и т.п.")
    quote: str = Field(..., description="Дословная цитата из запроса пользователя.")
    interpretation: str = Field(..., description="Что этот маркер выдаёт о позиции/состоянии пользователя.")


class ProfileContradiction(BaseModel):
    profile_fact: str = Field(..., description="Факт/паттерн из user_profile.json.")
    observed: str = Field(..., description="Что в текущем запросе ему противоречит.")
    note: str = Field(..., description="Острый комментарий Агента 1.")


class InitialExtraction(BaseModel):
    domain: str = Field(..., description="Домен проблемы: career, business, finance, relationships, health, education, life-decision, other.")
    problem_type: str = Field(..., description="Тип тупика: stuck-decision, avoidance, conflict, procrastination, dependency, other.")
    urgency_level: str = Field(..., description="Уровень срочности: low, medium, high, critical.")
    explicit_facts: List[str] = Field(default_factory=list, description="Явные факты, прямо заявленные пользователем.")
    linguistic_markers: List[LinguisticMarker] = Field(default_factory=list, description="Микро-лингвистический разбор: маркеры между строк.")
    context_gaps: List[str] = Field(default_factory=list, description="3–5 жёстких 'белых пятен' реальности, без которых масштаб не ясен.")
    profile_contradictions: List[ProfileContradiction] = Field(default_factory=list, description="Расхождения текущего запроса с профилем.")


# --------------------------------------------------------------------------- #
# 2. UI-пакет калибровки (calibration_schema)
# --------------------------------------------------------------------------- #
class ChipOption(BaseModel):
    id: str = Field(..., description="Короткий стабильный id варианта.")
    label: str = Field(..., description="Короткий ответ 1–3 слова.")


class ChipGroup(BaseModel):
    id: str = Field(..., description="id группы параметров.")
    label: str = Field(..., description="Название параметра реальности.")
    multi: bool = Field(default=False, description="true = мультивыбор, false = одиночный выбор.")
    options: List[ChipOption] = Field(..., min_length=2, max_length=4, description="3–4 варианта.")


class OptionalQuestion(BaseModel):
    id: str = Field(..., description="id открытого микро-вопроса.")
    question: str = Field(..., description="Острый, нестандартный открытый вопрос в слепую зону.")


class CalibrationSchema(BaseModel):
    chip_groups: List[ChipGroup] = Field(..., min_length=3, max_length=5, description="3–5 групп быстрых переключателей.")
    optional_questions: List[OptionalQuestion] = Field(default_factory=list, max_length=2, description="1–2 опциональных микро-вопроса.")


# --------------------------------------------------------------------------- #
# 3. Комбинированный вывод Агента 1 для /start
# --------------------------------------------------------------------------- #
class StartAnalysis(BaseModel):
    initial_extraction: InitialExtraction
    calibration_schema: CalibrationSchema


# --------------------------------------------------------------------------- #
# 4. Итоговый контекст сессии (SessionContextPayload) — результат Итерации 1
# --------------------------------------------------------------------------- #
class ProfileInsights(BaseModel):
    pulled_facts: List[str] = Field(default_factory=list, description="Актуальные факты, подтянутые из user_profile.json.")
    contradictions: List[ProfileContradiction] = Field(default_factory=list)
    blind_spots: List[str] = Field(default_factory=list, description="Латентные подозрения из профиля, релевантные запросу.")


class CalibrationCapture(BaseModel):
    chips: Dict[str, Any] = Field(default_factory=dict, description="Выбранные чипсы: {group_id: option_id | [option_id,...]}.")
    optional_answers: Dict[str, str] = Field(default_factory=dict, description="Ответы на опциональные вопросы.")
    skipped: bool = Field(default=False, description="Пропущена ли калибровка целиком.")


class FinalContextPayload(BaseModel):
    session_id: str
    created_at: str
    raw_query: str
    domain: str
    problem_type: str
    urgency_level: str
    explicit_facts: List[str] = Field(default_factory=list)
    linguistic_analysis: List[LinguisticMarker] = Field(default_factory=list)
    context_gaps: List[str] = Field(default_factory=list)
    profile_insights: ProfileInsights = Field(default_factory=ProfileInsights)
    calibration: CalibrationCapture = Field(default_factory=CalibrationCapture)
    agent_summary: str = Field(default="", description="Жёсткий синтезированный вердикт Агента 1.")
    ready_for_next_stage: bool = True


# --------------------------------------------------------------------------- #
# 5. Входные тела запросов API
# --------------------------------------------------------------------------- #
class StartRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=4000)


class CalibrateRequest(BaseModel):
    selected_chips: Dict[str, Any] = Field(default_factory=dict)
    optional_answers: Dict[str, str] = Field(default_factory=dict)
    skipped: bool = Field(default=False)


# --------------------------------------------------------------------------- #
# 6. Вспомогательные
# --------------------------------------------------------------------------- #
def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def start_analysis_schema() -> Dict[str, Any]:
    """JSON-схема для передачи в LLM при вызове Агента 1 (этап start)."""
    return StartAnalysis.model_json_schema()
