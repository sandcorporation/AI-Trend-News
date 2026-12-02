"""문의 두 표의 보존·삭제 규칙(#259·#274) — 단일 출처. `tests/test_inquiries_retention.py`·
`tests/test_personal_data_retention.py`가 고정한다.

| 대상 | 규칙 |
| --- | --- |
| `Inquiry` 보냄 | 전달 성공 즉시 지운다(저장하지 않는다, ADR 0003) |
| `Inquiry` 대기·영구실패 | 접수 시각 1년(`INQUIRY_KEEP`) 뒤 정책 `inquiry.keep_1y`가 지운다 |
| `SubmitAttempt` | 창(15분) 지난 것은 제출 때 지운다. 남은 것은 90일 뒤 `submit_attempt.keep_90d` |

두 정책은 키트 `privacy.retention` 정책이다(`register_policies`, 앱 `ready()`에서 등록). 파기는
`services/personal_data.py`가 돌린다(`manage.py purge_personal_data`, 스케줄러). 지울 때마다 키트가
**원장에 먼저 한 줄을 적고**(실패하면 아무 것도 지우지 않는다) 같은 트랜잭션에서 지운다.
기간을 바꾸면 `docs/ops/personal-data.md`와 방침 문구도 같은 PR에서 고친다(대표 결정 2026-12-02).
"""

from datetime import datetime, timedelta

from sandcorp_kit.privacy.retention import RetentionPolicy, register

from inquiries.models import Inquiry, SubmitAttempt

SUBMIT_ATTEMPT_WINDOW = timedelta(minutes=15)
SUBMIT_ATTEMPT_LIMIT = 5
INQUIRY_KEEP = timedelta(days=365)
SUBMIT_ATTEMPT_KEEP = timedelta(days=90)

INQUIRY_POLICY = RetentionPolicy(
    name="inquiry.keep_1y",
    model=Inquiry,
    basis_field="created_at",
    period=f"{INQUIRY_KEEP.days}d",
    action="delete",
)
SUBMIT_ATTEMPT_POLICY = RetentionPolicy(
    name="submit_attempt.keep_90d",
    model=SubmitAttempt,
    basis_field="at",
    period=f"{SUBMIT_ATTEMPT_KEEP.days}d",
    action="delete",
)
POLICIES = (INQUIRY_POLICY, SUBMIT_ATTEMPT_POLICY)


def register_policies() -> None:
    """두 정책을 키트에 등록한다(멱등). `InquiriesConfig.ready`가 부른다."""
    for policy in POLICIES:
        register(policy)


def purge_stale_attempts(now: datetime) -> int:
    """창(15분)을 넘은 제출 기록을 지운다. 정확히 창 길이만큼 된 것은 아직 창 안이다."""
    deleted, _ = SubmitAttempt.objects.filter(at__lt=now - SUBMIT_ATTEMPT_WINDOW).delete()
    return deleted


def recent_attempts(ip: str, now: datetime) -> int:
    return SubmitAttempt.objects.filter(ip=ip, at__gte=now - SUBMIT_ATTEMPT_WINDOW).count()
