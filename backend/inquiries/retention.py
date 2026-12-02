"""문의 두 표의 보존·삭제 규칙(#259) — 지금 동작의 단일 출처.

키트 개인정보 모듈(`kit_privacy`)의 보관 정책은 쓰지 않는다: 지금 동작에는 옮길 기한이 없고
(보냄=즉시 삭제, 대기·영구실패=기한 없음) 정책을 등록하면 그것이 새 자동 삭제가 된다.
이 파일이 규칙을 말하고 `tests/test_inquiries_retention.py`가 고정한다. 바꾸려면 #259의
「결정 필요」를 먼저 정한다.

| 대상 | 규칙 |
| --- | --- |
| `Inquiry` 보냄 | 전달 성공 즉시 지운다(저장하지 않는다, ADR 0003) |
| `Inquiry` 대기·영구실패 | 기한 없음. 대기는 보내면 지워지고 영구실패는 대표가 admin에서 지운다 |
| `SubmitAttempt` | 요청 제한 창(`SUBMIT_ATTEMPT_WINDOW`)이 지난 것은 **제출 때** 지운다 |
"""

from datetime import datetime, timedelta

from inquiries.models import SubmitAttempt

SUBMIT_ATTEMPT_WINDOW = timedelta(minutes=15)
SUBMIT_ATTEMPT_LIMIT = 5


def purge_stale_attempts(now: datetime) -> int:
    """창(15분)을 넘은 제출 기록을 지운다. 정확히 창 길이만큼 된 것은 아직 창 안이다."""
    deleted, _ = SubmitAttempt.objects.filter(at__lt=now - SUBMIT_ATTEMPT_WINDOW).delete()
    return deleted


def recent_attempts(ip: str, now: datetime) -> int:
    return SubmitAttempt.objects.filter(ip=ip, at__gte=now - SUBMIT_ATTEMPT_WINDOW).count()
