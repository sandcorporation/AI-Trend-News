"""문의 접수·전달 규칙(ADR 0003). 이 사이트는 저장하지 않고 portfolio로 전달만 한다.

제출 → (honeypot이면 조용히 성공) → IP 요청 제한 확인 → 검증 → 제출 1회로 기록
→ 대기열에 넣고 즉시 1회 전송. 검증에 실패한 제출은 제한에 세지 않는다.
성공하면 지우고, 재시도할 실패면 대기로 남기며, 4xx면 영구실패로 표시해 admin에 남긴다.
로그에는 id·상태만 남기고 내용·연락처는 남기지 않는다.
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime

from django.conf import settings
from django.db import transaction
from sandcorp_kit.core.errors import KitConfigError

from adapters.portfolio import (
    SITE,
    InquiryPayload,
    PermanentError,
    TransientError,
    get_gateway,
    is_configured,
)
from core.korean import josa
from inquiries.models import Inquiry, SubmitAttempt
from inquiries.retention import (
    SUBMIT_ATTEMPT_LIMIT,
    SUBMIT_ATTEMPT_WINDOW,
    purge_stale_attempts,
    recent_attempts,
)

logger = logging.getLogger("inquiries")

RATE_WINDOW = SUBMIT_ATTEMPT_WINDOW
RATE_LIMIT = SUBMIT_ATTEMPT_LIMIT
LIMITS = {"name": 50, "company": 100, "contact": 200, "message": 5000}
CONTACT_FORMAT_ERROR = "이메일이나 전화번호를 적어 주세요."
PHONE_MIN_DIGITS = 9
_EMAIL = re.compile(r"[^@\s]+@[^@\s.]+(\.[^@\s.]+)+")
_PHONE = re.compile(r"[0-9+() -]+")


class RateLimited(Exception):
    pass


@dataclass
class InquiryInvalid(Exception):
    errors: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Submission:
    name: str
    company: str
    contact: str
    message: str
    kind: str
    honeypot: str = ""


def _is_reachable(contact: str) -> bool:
    """이메일(도메인에 점)이거나 전화번호(숫자 9자리 이상)인가."""
    if _EMAIL.fullmatch(contact):
        return True
    digits = sum(c.isdigit() for c in contact)
    return bool(_PHONE.fullmatch(contact)) and digits >= PHONE_MIN_DIGITS


def _validate(s: Submission) -> dict[str, str]:
    errors: dict[str, str] = {}
    for key, label in (("name", "이름"), ("contact", "연락처"), ("message", "내용")):
        if not getattr(s, key).strip():
            errors[key] = f"{josa(label, '을/를')} 입력해 주세요."
    for key, limit in LIMITS.items():
        if len(getattr(s, key)) > limit:
            errors.setdefault(key, f"{limit}자 이하로 입력해 주세요.")
    if s.contact.strip() and not _is_reachable(s.contact.strip()):
        errors.setdefault("contact", CONTACT_FORMAT_ERROR)
    if s.kind not in Inquiry.Kind.values:
        errors["kind"] = "종류를 고르세요."
    return errors


def _check_rate(ip: str, now: datetime) -> None:
    purge_stale_attempts(now)
    if recent_attempts(ip, now) >= RATE_LIMIT:
        raise RateLimited


def _create(s: Submission) -> Inquiry:
    """대기열 행을 만든다. 이름·연락처는 봉인 열에 쓰고, 옛 평문 열은 봉인 이전을 되돌릴 수 있게
    설정(`INQUIRY_PLAINTEXT_MIRROR`)이 켜 둔 동안만 같이 쓴다.

    암호화 키가 없거나 깨져 봉인하지 못해도 문의를 잃지 않는다: 오류를 남기고(Sentry) 평문 열에만
    써서 전달하고, 키를 고친 뒤 `manage.py seal_inquiries`가 봉인 열로 옮긴다."""
    name, contact = s.name.strip(), s.contact.strip()
    mirror = settings.INQUIRY_PLAINTEXT_MIRROR
    common = {"company": s.company.strip(), "message": s.message.strip(), "kind": s.kind}
    try:
        with transaction.atomic():
            return Inquiry.objects.create(
                name_enc=name,
                contact_enc=contact,
                name=name if mirror else "",
                contact=contact if mirror else "",
                **common,
            )
    except KitConfigError as error:
        logger.error("문의를 봉인하지 못해 평문 열에만 둔다 — 암호화 키를 확인 (%s)", error)
        return Inquiry.objects.create(name=name, contact=contact, **common)


def submit(s: Submission, ip: str, now: datetime) -> None:
    """접수한다. honeypot이 차 있으면 아무것도 하지 않고 돌아온다(겉으로는 성공)."""
    if s.honeypot.strip():
        return
    _check_rate(ip, now)
    errors = _validate(s)
    if errors:
        raise InquiryInvalid(errors)
    SubmitAttempt.objects.create(ip=ip, at=now)
    inquiry = _create(s)
    deliver(inquiry, now)


def _payload(inquiry: Inquiry) -> InquiryPayload:
    return {
        "name": inquiry.name_value,
        "company": inquiry.company,
        "contact": inquiry.contact_value,
        "message": inquiry.message,
        "site": SITE,
        "kind": inquiry.kind,
    }


def deliver(inquiry: Inquiry, now: datetime) -> bool:
    """한 건을 보낸다. 보내서 지웠으면 True. 설정이 비면 시도하지 않고 대기로 둔다."""
    if inquiry.status != Inquiry.Status.PENDING:
        return False
    if not is_configured():
        logger.warning("문의 %s: PORTFOLIO_INQUIRY_* 설정 없음 — 대기열에만 둔다", inquiry.pk)
        return False
    inquiry.attempts += 1
    try:
        get_gateway().send(_payload(inquiry))
    except PermanentError as error:
        inquiry.status = Inquiry.Status.FAILED
        inquiry.last_error = str(error)[:200]
        inquiry.save(update_fields=["status", "attempts", "last_error"])
        logger.error("문의 %s: 영구 실패 (%s)", inquiry.pk, inquiry.last_error)
        return False
    except TransientError as error:
        inquiry.last_error = str(error)[:200]
        inquiry.save(update_fields=["attempts", "last_error"])
        logger.warning("문의 %s: 전송 실패, 재시도 대기 (%s)", inquiry.pk, inquiry.last_error)
        return False
    logger.info("문의 %s: 전달 완료, 대기열에서 지움", inquiry.pk)
    inquiry.delete()
    return True


def resend_pending(now: datetime) -> tuple[int, int]:
    """대기 건을 모두 다시 보낸다. (보내서 지운 수, 아직 대기인 수)를 돌려준다."""
    sent = 0
    for inquiry in Inquiry.objects.filter(status=Inquiry.Status.PENDING):
        if deliver(inquiry, now):
            sent += 1
    return sent, Inquiry.objects.filter(status=Inquiry.Status.PENDING).count()
