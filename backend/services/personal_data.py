"""보관 기간이 지난 개인정보 파기(#274) — 문의 1년·제출 시도 90일·접속기록 1년.

지우는 일은 전부 키트 개인정보 모듈이 한다. 정보주체 한 건마다 **원장에 먼저 한 줄을 적고**
(원장 쓰기가 실패하면 그 묶음은 아무 것도 지우지 않는다), 같은 트랜잭션에서 지우고 파기 기록
(`PurgedSubject`·`PurgeLog`)과 감사 행을 남긴다. 정책은 `inquiries/retention.py`에 있고 이 모듈은
앞뒤만 맡는다:

- 원장 폴더가 이미 있고 마운트인지 확인한다 — 키트 로컬 어댑터는 없는 폴더를 스스로 만들어서
  컨테이너와 함께 사라지는 원장에 쓰고도 「성공」으로 친다. 확인에 실패하면 아무 것도 지우지 않는다.
- `dry_run`은 원장·DB를 건드리지 않고 지울 수 있는 건수만 센다(운영에서 첫 실행 전에 본다).
- 접속기록(`kit_privacy` `AccessLog`)은 보관 기간(`ACCESS_LOG_RETENTION`, 기본 1년)이 지난 앞쪽만
  키트 함수가 지운다.
"""

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.utils import timezone
from sandcorp_kit.core.context import DEFAULT_TENANT_SLUG, default_tenant, with_tenant
from sandcorp_kit.core.ext.adapter import Adapter
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.privacy import access
from sandcorp_kit.privacy import slots as privacy_slots
from sandcorp_kit.privacy.models import AccessLog
from sandcorp_kit.privacy.retention import due, run_policy

from inquiries.retention import INQUIRY_POLICY, SUBMIT_ATTEMPT_POLICY

logger = logging.getLogger("personal_data")


class LedgerNotReady(RuntimeError):
    """파기 원장 폴더가 없거나 마운트가 아니다 — 아무 것도 지우지 않았다."""


@dataclass(frozen=True)
class Pruned:
    inquiries: int  # 지운(dry-run이면 지울 수 있는) 문의
    submit_attempts: int
    access_logs: int  # dry-run에서는 기간이 지난 행 수(실제로는 앞쪽 연속분만 지운다)


def check_ledger_ready() -> None:
    root = privacy_slots.ledger.resolve()
    if not isinstance(root, Adapter) or root.fake:
        return  # 키트의 메모리 원장(시험·데모)
    folder = root.option("ROOT")
    if not folder or not os.path.isdir(folder):
        raise LedgerNotReady("파기 원장 폴더가 없다 — 호스트 폴더를 만들고 마운트한다")
    if settings.PURGE_LEDGER_REQUIRE_MOUNT and not os.path.ismount(folder):
        raise LedgerNotReady("파기 원장 폴더가 마운트된 볼륨이 아니다")


def _count(due_at: datetime, at: datetime) -> Pruned:
    """`dry_run` — 읽기만 한다. 키트 `default_tenant()`는 기본 테넌트가 없으면 만들어 버려서(INSERT)
    부르지 않고 조회만 한다. 테넌트가 없으면 파기 기록·접속기록도 없으니 문의·제출 시도는
    기한이 지난 것 전부, 접속기록은 0이다."""
    tenant = Tenant.objects.filter(slug=DEFAULT_TENANT_SLUG).first()
    if tenant is None:
        return Pruned(
            INQUIRY_POLICY.model._default_manager.filter(due(INQUIRY_POLICY, due_at)).count(),
            SUBMIT_ATTEMPT_POLICY.model._default_manager.filter(
                due(SUBMIT_ATTEMPT_POLICY, due_at)
            ).count(),
            0,
        )
    with with_tenant(tenant):
        return Pruned(
            run_policy(INQUIRY_POLICY, due_at, dry_run=True),
            run_policy(SUBMIT_ATTEMPT_POLICY, due_at, dry_run=True),
            AccessLog.objects.filter(at__lt=at - access.retention()).count(),
        )


def prune(now: datetime | None = None, *, dry_run: bool = False) -> Pruned:
    """기간이 지난 문의·제출 시도·접속기록을 파기한다. `dry_run`이면 건수만 센다."""
    at = now or timezone.now()
    if not dry_run:
        check_ledger_ready()
    # 키트는 `기준 시각 <= at - 기간`을 기한 지남으로 본다. 규칙은 「1년이 지나면」(엄격한 `<`)이라
    # 1µs(DB 해상도) 일찍 잡아 정확히 1년 된 행은 아직 남긴다.
    due_at = at - timedelta(microseconds=1)
    if dry_run:
        result = _count(due_at, at)
    else:
        with with_tenant(default_tenant()):
            result = Pruned(
                run_policy(INQUIRY_POLICY, due_at),
                run_policy(SUBMIT_ATTEMPT_POLICY, due_at),
                access.purge_expired(at),
            )
    logger.info(
        "개인정보 파기%s: 문의 %d·제출 시도 %d·접속기록 %d",
        "(건수만)" if dry_run else "",
        result.inquiries,
        result.submit_attempts,
        result.access_logs,
    )
    return result
