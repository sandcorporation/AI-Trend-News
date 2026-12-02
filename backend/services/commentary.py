"""AI 분석(논평) 규칙(#51). 편집자는 추천이면서 게시된 기사에만 쓰고, 숨긴 분석은 못 덮어쓴다.

추천이 풀리거나 비게시가 되어도 분석은 지우지 않는다. 공개 화면은 `public_commentary`만 쓴다.
`predictions`는 `{claim, horizon, basis}`로 저장하고, 저장할 때마다 `services/predictions.py`가
`Prediction` 행으로 동기화한다(평가된 행은 유지). `watchpoints`(지켜볼 신호)는 문자열 0~3개(#60).
예측 문장 속 명시 날짜가 기한(작성일 + 기간)보다 늦으면 검증 오류다(#191).
"""

from datetime import date
from typing import TypedDict

from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, TypeAdapter, ValidationError

from articles.models import Article, Commentary
from core.korean import josa
from services import articles, claim_dates
from services import predictions as predictions_svc
from services.articles import Actor
from services.audit import audit_owner_write

MAX_TEXT_LENGTH = 900  # 배경·의미·전망 각각. 문단은 빈 줄(\n\n)로 나눈다(#60)
MAX_OPINION_LENGTH = 240
MAX_CLAIM_LENGTH = 120
MAX_BASIS_LENGTH = 300
MAX_PREDICTIONS = 3
MAX_WATCHPOINTS = 3
MAX_WATCHPOINT_LENGTH = 160
HORIZONS = {"1m": "1개월", "3m": "3개월", "6m": "6개월", "12m": "12개월"}


class CommentaryError(Exception):
    """분석 규칙 위반의 공통 부모."""


class CommentaryNotAllowed(CommentaryError):
    pass


class CommentaryHidden(CommentaryError):
    pass


class InvalidCommentary(CommentaryError):
    pass


class PredictionIn(BaseModel):
    """편집자가 넘기는 예측 문장 하나. 길이·기간 검증은 서비스가 한다."""

    claim: str
    horizon: str
    basis: str = ""


class PredictionData(TypedDict):
    claim: str
    horizon: str
    basis: str


def _clean(label: str, value: str, limit: int) -> str:
    value = value.replace("\r\n", "\n").strip()
    if not value or len(value) > limit:
        raise InvalidCommentary(
            f"{josa(label, '은/는')} 1~{limit}자여야 합니다(지금 {len(value)}자)."
        )
    return value


def _check_claim_date(claim: str, horizon: str, created: date) -> None:
    """문장 속 명시 날짜가 기한보다 늦으면 `InvalidCommentary`(#191)."""
    stated = claim_dates.deadline(claim, created)
    due = predictions_svc.due_date_for(created, horizon)
    if stated is not None and stated > due:
        raise InvalidCommentary(
            f"예측 문장 속 날짜({stated:%Y-%m-%d})가 기한({due:%Y-%m-%d} = 작성일 "
            f"{created:%Y-%m-%d} + {HORIZONS[horizon]})보다 늦습니다. 기간을 늘리거나 "
            f"날짜를 기한 안으로 고치세요: {claim}"
        )


def _clean_predictions(
    predictions: list[PredictionIn], created: date | None
) -> list[PredictionData]:
    if len(predictions) > MAX_PREDICTIONS:
        raise InvalidCommentary(
            f"예측 문장은 {MAX_PREDICTIONS}개까지입니다(지금 {len(predictions)}개)."
        )
    cleaned: list[PredictionData] = []
    for p in predictions:
        if p.horizon not in HORIZONS:
            raise InvalidCommentary(
                f"예측 기간은 {', '.join(HORIZONS)} 중 하나여야 합니다: {p.horizon}"
            )
        claim = _clean("예측 문장", p.claim, MAX_CLAIM_LENGTH)
        if created is not None:
            _check_claim_date(claim, p.horizon, created)
        cleaned.append(
            {
                "claim": claim,
                "horizon": p.horizon,
                "basis": _clean("예측 근거", p.basis, MAX_BASIS_LENGTH),
            }
        )
    return cleaned


def _clean_watchpoints(watchpoints: list[str]) -> list[str]:
    if len(watchpoints) > MAX_WATCHPOINTS:
        raise InvalidCommentary(
            f"지켜볼 신호는 {MAX_WATCHPOINTS}개까지입니다(지금 {len(watchpoints)}개)."
        )
    return [_clean("지켜볼 신호", w, MAX_WATCHPOINT_LENGTH) for w in watchpoints]


_PREDICTIONS_JSON = TypeAdapter(list[PredictionIn])
_WATCHPOINTS_JSON = TypeAdapter(list[str])


def parse_predictions_json(value: object) -> list[PredictionIn]:
    """admin 폼의 JSON 칸을 `clean_fields` 입력으로. 빈 칸은 빈 목록, 모양이 틀리면 거절."""
    try:
        return _PREDICTIONS_JSON.validate_python([] if value is None else value)
    except ValidationError:
        raise InvalidCommentary(
            '예측 문장 형식은 [{"claim": 문장, "horizon": 기간, "basis": 근거}] 목록입니다.'
        ) from None


def parse_watchpoints_json(value: object) -> list[str]:
    try:
        return _WATCHPOINTS_JSON.validate_python([] if value is None else value)
    except ValidationError:
        raise InvalidCommentary("지켜볼 신호 형식은 문자열 목록입니다.") from None


_TEXT_RULES = {
    "background": ("배경", MAX_TEXT_LENGTH),
    "significance": ("의미", MAX_TEXT_LENGTH),
    "outlook_bull": ("낙관 관점", MAX_TEXT_LENGTH),
    "outlook_bear": ("회의 관점", MAX_TEXT_LENGTH),
    "opinion": ("의견", MAX_OPINION_LENGTH),
}


def clean_text(name: str, value: str) -> str:
    """글 칸 하나의 길이를 검사하고 다듬는다."""
    label, limit = _TEXT_RULES[name]
    return _clean(label, value, limit)


class CommentaryFields(TypedDict):
    background: str
    significance: str
    outlook_bull: str
    outlook_bear: str
    opinion: str
    predictions: list[PredictionData]
    watchpoints: list[str]


def clean_fields(
    *,
    background: str,
    significance: str,
    outlook_bull: str,
    outlook_bear: str,
    opinion: str,
    predictions: list[PredictionIn],
    watchpoints: list[str] | None = None,
    created: date | None = None,
) -> CommentaryFields:
    """저장 없이 길이·개수(와 `created`가 있으면 예측 문장 속 날짜)를 검사하고 다듬은 값을 돌려준다.
    어기면 `InvalidCommentary`. `created`는 분석 작성일(KST) — 기한의 기준이다.

    `upsert_commentary`와 편집 파이프라인 3단계(`services/editor_commentary.py`)가 함께 쓴다.
    """
    return {
        "background": clean_text("background", background),
        "significance": clean_text("significance", significance),
        "outlook_bull": clean_text("outlook_bull", outlook_bull),
        "outlook_bear": clean_text("outlook_bear", outlook_bear),
        "opinion": clean_text("opinion", opinion),
        "predictions": _clean_predictions(predictions, created),
        "watchpoints": _clean_watchpoints(watchpoints or []),
    }


def clean_json_field(name: str, value: object, *, created: date) -> object:
    """admin 폼의 JSON 칸(`predictions`·`watchpoints`) 하나를 읽고 검사한다."""
    if name == "predictions":
        return _clean_predictions(parse_predictions_json(value), created)
    return _clean_watchpoints(parse_watchpoints_json(value))


@transaction.atomic
def upsert_commentary(
    actor: Actor,
    article_id: int,
    *,
    background: str,
    significance: str,
    outlook_bull: str,
    outlook_bear: str,
    opinion: str,
    predictions: list[PredictionIn],
    watchpoints: list[str] | None = None,
) -> Commentary:
    """기사당 분석 하나를 만들거나 갱신한다. 편집자는 추천이면서 게시된 기사만, 숨긴 분석은 불가."""
    article = articles.get_article(article_id)
    if actor is Actor.EDITOR and not (article.featured and article.published):
        raise CommentaryNotAllowed(
            f"추천이면서 게시된 기사에만 분석을 쓸 수 있습니다: {article_id} "
            f"(게시 {article.published}, 추천 {article.featured})"
        )
    existing = Commentary.objects.select_for_update().filter(article=article).first()
    written = existing.created_at if existing is not None else timezone.now()
    fields = clean_fields(
        background=background,
        significance=significance,
        outlook_bull=outlook_bull,
        outlook_bear=outlook_bear,
        opinion=opinion,
        predictions=predictions,
        watchpoints=watchpoints,
        created=timezone.localtime(written).date(),
    )
    if existing is None:
        created = Commentary.objects.create(article=article, **fields)
        predictions_svc.sync_predictions(created)
        audit_owner_write(actor, "commentary.upsert", "commentary", created.pk, fields=fields)
        return created
    if existing.hidden and actor is Actor.EDITOR:
        raise CommentaryHidden(
            f"기사 {article_id}의 분석은 대표가 숨겼으므로 편집자가 덮어쓸 수 없습니다."
        )
    for name, value in fields.items():
        setattr(existing, name, value)
    existing.save()
    predictions_svc.sync_predictions(existing)
    audit_owner_write(actor, "commentary.upsert", "commentary", existing.pk, fields=fields)
    return existing


def public_commentary(article: Article) -> Commentary | None:
    """공개 화면용: 숨기지 않았고 기사가 게시 상태일 때만."""
    if not article.published:
        return None
    try:
        found = article.commentary  # 공개 조회가 select_related로 이미 읽어 둔다
    except Commentary.DoesNotExist:
        return None
    return None if found.hidden else found
