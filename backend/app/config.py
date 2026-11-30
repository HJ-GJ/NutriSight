"""구현 선택·저장소 경로·시연일 설정과 설정 오류.

환경 변수(대소문자 무시)와 `backend/.env`에서 읽는다. 환경 변수가 dotenv보다 우선한다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.recommender.rag_sources import DEFAULT_MANIFEST_PATH, DEFAULT_SOURCES_DIR

# 실행 위치와 무관하게 `config.py` 위치에서 저장소 루트와 `backend/.env`를 계산한다.
REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
DEFAULT_VAR_DIR = REPO_ROOT / "var"
DEFAULT_SEED_PATH = REPO_ROOT / "data" / "seed" / "demo_seed.json"
DEFAULT_FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"
DEFAULT_IMPLEMENTATION = "fake"
DEFAULT_NUTRITION_ENGINE = "rule"
DEFAULT_PATIENT_DATA = "sqlite"
DEFAULT_FAKE_INTAKE_DELAY_S = 2.0
DEFAULT_RECOMMENDATION_TIMEOUT_S = 120.0
DEFAULT_INTAKE_WORKERS = 2
DEFAULT_INTAKE_TIMEOUT_S = 60.0
DEFAULT_INTAKE_AUTO_RETRIES = 1
DEFAULT_INTAKE_RETRY_DELAY_S = 2.0
DEFAULT_INTAKE_MODEL = "claude-sonnet-5-5"
DEFAULT_UPLOAD_MAX_BYTES = 10_485_760  # 10 MiB
DEFAULT_AGENT = "fake"
DEFAULT_AGENT_MODEL = "claude-sonnet-5-5"
DEFAULT_AGENT_EFFORT = "medium"
DEFAULT_AGENT_MAX_TOKENS = 8000
DEFAULT_AGENT_TURN_TIMEOUT_S = 120.0
DEFAULT_FAKE_AGENT_TOKEN_DELAY_S = 0.02
DEFAULT_RAG_EMBEDDING_MODEL = "text-embedding-3-large"
DEFAULT_RAG_MIN_RELEVANCE_SCORE = 0.50
DEFAULT_RAG_LOCAL_MODEL = "bge_m3_int8"

AgentEffort = Literal["low", "medium", "high"]

_DEMO_DATE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
DEMO_DATE_FORMAT_ERROR = "시연일 형식이 잘못됐다(YYYY-MM-DD)"


class ConfigError(Exception):
    """설정값으로 구현을 만들 수 없거나(등록되지 않은 이름 등) 형식이 잘못됐을 때 던진다."""


class Settings(BaseSettings):
    """다섯 계약과 채팅 모델의 구현 이름, 실행 설정.

    실행 설정은 Fake 섭취 추정 지연·시나리오, 추천 생성 시간 제한, 사진 분석 작업(워커 수·시간
    제한·자동 재시도)과 업로드 크기 상한, 대화 에이전트(채팅 모델·effort·토큰 상한·턴 시간 제한·
    가짜 모델 지연), 가이드라인 검색(RAG), 저장소 경로, 시연일, 프론트엔드 빌드 경로다.
    환자 데이터 포트는 `sqlite`, 판단 알고리즘은 `rule`, 나머지 구현과 채팅 모델은 `fake`가
    기본이다.
    """

    model_config = SettingsConfigDict(env_file=BACKEND_ENV_FILE, extra="ignore")

    intake_adapter: str = DEFAULT_IMPLEMENTATION
    anthropic_api_key: SecretStr | None = None
    nutrition_engine: str = DEFAULT_NUTRITION_ENGINE
    guideline_search: str = DEFAULT_IMPLEMENTATION
    patient_data: str = DEFAULT_PATIENT_DATA
    recommender: str = DEFAULT_IMPLEMENTATION
    fake_intake_delay_s: float = Field(default=DEFAULT_FAKE_INTAKE_DELAY_S, ge=0)
    # 추천 생성기 시간 제한(초). 실행 중 생성을 멈추는 유일한 수단이다(스펙 3.2).
    recommendation_timeout_s: float = Field(default=DEFAULT_RECOMMENDATION_TIMEOUT_S, gt=0)
    # `meal_order_id → FakeScenario 값`(JSON). 값 검사는 `wiring`이 `FakeEstimator`를 만들 때 한다.
    fake_intake_scenarios: dict[str, str] = Field(default_factory=dict)
    # 사진 분석 작업 설정(스펙 3.9): 워커 수 = 동시 섭취 추정 호출 수, 한 번의 시간 제한(초),
    # 실패 때 자동 재시도 횟수, 재시도 전 대기(초), 업로드 파일 크기 상한(바이트).
    # 시간 제한은 Claude SDK timeout에도 같은 값으로 쓴다(SDK는 재시도하지 않는다).
    intake_workers: int = Field(default=DEFAULT_INTAKE_WORKERS, ge=1)
    intake_timeout_s: float = Field(default=DEFAULT_INTAKE_TIMEOUT_S, gt=0)
    intake_auto_retries: int = Field(default=DEFAULT_INTAKE_AUTO_RETRIES, ge=0)
    intake_retry_delay_s: float = Field(default=DEFAULT_INTAKE_RETRY_DELAY_S, ge=0)
    # `INTAKE_ADAPTER=claude`가 부르는 모델 ID
    intake_model: str = Field(default=DEFAULT_INTAKE_MODEL, min_length=1)
    upload_max_bytes: int = Field(default=DEFAULT_UPLOAD_MAX_BYTES, gt=0)
    # 대화 에이전트 설정(대화 스펙 3.8): 채팅 모델 등록부 이름, `real`의 모델 ID·effort·응답 한 번의
    # 토큰 상한(thinking 포함), 대화 한 턴의 시간 제한(초), 가짜 모델의 답변 조각 간격(초).
    agent: str = DEFAULT_AGENT
    agent_model: str = DEFAULT_AGENT_MODEL
    agent_effort: AgentEffort = DEFAULT_AGENT_EFFORT
    agent_max_tokens: int = Field(default=DEFAULT_AGENT_MAX_TOKENS, ge=1)
    agent_turn_timeout_s: float = Field(default=DEFAULT_AGENT_TURN_TIMEOUT_S, gt=0)
    fake_agent_token_delay_s: float = Field(default=DEFAULT_FAKE_AGENT_TOKEN_DELAY_S, ge=0)
    # 가이드라인 검색(RAG) 단일 설정 경로(#22) 및 로컬 ONNX 하이브리드 설정
    openai_api_key: SecretStr | None = None
    openai_base_url: str | None = None
    rag_embedding_model: str = Field(default=DEFAULT_RAG_EMBEDDING_MODEL, min_length=1)
    rag_chroma_dir: Path | None = None
    rag_min_relevance_score: float = Field(default=DEFAULT_RAG_MIN_RELEVANCE_SCORE, ge=-1.0, le=1.0)
    rag_sources_dir: Path = DEFAULT_SOURCES_DIR
    rag_manifest_path: Path = DEFAULT_MANIFEST_PATH
    rag_bm25_min_score: float = Field(default=0.0, ge=0.0)
    rag_hybrid_candidate_k: int = Field(default=10, ge=1)
    rag_hybrid_rrf_k: int = Field(default=60, ge=1)
    rag_rerank_model_dir: Path | None = None
    rag_rerank_max_tokens: int = Field(default=512, ge=32, le=8192)
    rag_rerank_top_n: int = Field(default=10, ge=1)
    rag_local_embedding_model: str = Field(default=DEFAULT_RAG_LOCAL_MODEL, min_length=1)
    rag_local_index_dir: Path | None = None
    rag_local_models_dir: Path | None = None
    rag_local_min_score: float | None = Field(default=None, ge=-1.0, le=1.0)
    rag_local_candidate_k: int = Field(default=10, ge=1)
    rag_local_rrf_k: int = Field(default=60, ge=1)
    rag_local_child_fetch_mult: int = Field(default=3, ge=1, le=10)
    var_dir: Path = DEFAULT_VAR_DIR
    seed_path: Path = DEFAULT_SEED_PATH
    # `pnpm build` 결과 디렉토리. `index.html`이 있을 때만 정적 제공을 켠다
    # (`docs/specs/frontend-shell-upload.md` '정적 제공과 SPA 대체 응답').
    frontend_dist: Path = DEFAULT_FRONTEND_DIST
    # 원문 그대로 둔다. 형식 검사는 `resolve_demo_date`가 한다(모듈 수준 앱 생성이 실패하지 않게).
    demo_date: str | None = None

    @field_validator(
        "rag_chroma_dir",
        "rag_rerank_model_dir",
        "rag_local_index_dir",
        "rag_local_models_dir",
        "rag_local_min_score",
        mode="before",
    )
    @classmethod
    def _empty_str_to_none(cls, value: object) -> object:
        """`.env`의 빈 문자열 설정(`KEY=`)을 `None`으로 정규화한다."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator(
        "rag_embedding_model",
        "rag_sources_dir",
        "rag_manifest_path",
        "rag_min_relevance_score",
        "rag_bm25_min_score",
        "rag_hybrid_candidate_k",
        "rag_hybrid_rrf_k",
        "rag_rerank_max_tokens",
        "rag_rerank_top_n",
        "rag_local_embedding_model",
        "rag_local_candidate_k",
        "rag_local_rrf_k",
        "rag_local_child_fetch_mult",
        mode="before",
    )
    @classmethod
    def _empty_str_to_default(cls, value: object, info: ValidationInfo) -> object:
        """비어 있는 필수 RAG 설정 문자열(`KEY=`)을 각 필드의 기본값으로 되돌린다."""
        if isinstance(value, str) and not value.strip():
            assert info.field_name is not None
            return cls.model_fields[info.field_name].default
        return value

    @field_validator(
        "var_dir",
        "seed_path",
        "frontend_dist",
        "rag_chroma_dir",
        "rag_sources_dir",
        "rag_manifest_path",
        "rag_rerank_model_dir",
        "rag_local_index_dir",
        "rag_local_models_dir",
    )
    @classmethod
    def _anchor_to_repo_root(cls, value: Path | None) -> Path | None:
        """`~`를 펼치고, 상대 경로는 실행 위치가 아니라 저장소 루트 기준으로 해석한다."""
        if value is None:
            return None
        expanded = value.expanduser()
        return expanded if expanded.is_absolute() else REPO_ROOT / expanded


@dataclass(frozen=True)
class StoragePaths:
    """`var_dir`에서 계산한 실행 중 파일 경로 묶음."""

    app_db: Path
    checkpoints_db: Path
    photos_dir: Path
    app_lock: Path
    intake_log: Path  # 섭취 추정 호출 로그(JSON Lines). 리셋은 지우지 않는다.


@dataclass(frozen=True)
class RagPaths:
    """`settings.var_dir` 또는 명시적 RAG 경로 설정에서 계산한 색인·모델 경로 묶음(#22)."""

    chroma_dir: Path
    local_index_dir: Path
    rerank_model_dir: Path


def storage_paths(settings: Settings) -> StoragePaths:
    """`settings.var_dir` 아래 업무 DB·대화 DB·사진 디렉토리·앱 잠금 파일·분석 로그 경로를 계산한다.

    경로만 계산하고 파일이나 디렉토리를 만들지 않는다.
    """
    var_dir = settings.var_dir
    return StoragePaths(
        app_db=var_dir / "app.db",
        checkpoints_db=var_dir / "checkpoints.db",
        photos_dir=var_dir / "photos",
        app_lock=var_dir / "app.lock",
        intake_log=var_dir / "logs" / "intake.jsonl",
    )


def rag_paths(settings: Settings) -> RagPaths:
    """`Settings`에서 Chroma·로컬 ONNX 하이브리드·Reranker 모델 기본 경로를 계산한다(#22)."""
    var_dir = settings.var_dir
    return RagPaths(
        chroma_dir=settings.rag_chroma_dir or (var_dir / "chroma_guidelines"),
        local_index_dir=settings.rag_local_index_dir or (var_dir / "local_guidelines"),
        rerank_model_dir=settings.rag_rerank_model_dir
        or (var_dir / "models" / "bge-reranker-v2-m3-onnx-int8"),
    )


def _parse_demo_date(raw: str) -> date:
    """`YYYY-MM-DD` 형식의 실제 날짜만 받는다. 아니면 `ConfigError`를 던진다."""
    if not _DEMO_DATE_PATTERN.fullmatch(raw):
        raise ConfigError(DEMO_DATE_FORMAT_ERROR)
    try:
        return date.fromisoformat(raw)
    except ValueError as err:
        raise ConfigError(DEMO_DATE_FORMAT_ERROR) from err


def resolve_demo_date(cli_value: str | None, settings: Settings, today: date) -> date:
    """시연일을 CLI 값 → 설정 `DEMO_DATE` → `today` 순서로 정한다.

    `None`만 미입력으로 본다. 입력한 값은 우선순위와 상관없이 모두 검사한다(스펙 3.2). 명시한
    빈 문자열을 포함해 `YYYY-MM-DD` 실제 날짜가 아니면
    `ConfigError("시연일 형식이 잘못됐다(YYYY-MM-DD)")`를 던진다.
    """
    setting_date = None if settings.demo_date is None else _parse_demo_date(settings.demo_date)
    cli_date = None if cli_value is None else _parse_demo_date(cli_value)
    return cli_date or setting_date or today
