from typing import Any

from django.core.management.base import BaseCommand
from sandcorp_kit.audit.context import audit_context
from sandcorp_kit.core.ops import system_principal

from services.retention import prune_items


class Command(BaseCommand):
    help = (
        "24시간 지난 미처리는 버림 처리, 30일 지난 미처리·버림·조회 집계는 지우고 "
        "편집 호출 입출력을 비운다."
    )

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django 명령 서명
        # 행위자는 `system`·`via=cli` — 스케줄러가 `call_command`로 불러도 같다.
        with audit_context(system_principal("foresight:prune_items", "cli")):
            result = prune_items()
        self.stdout.write(
            f"수집물 정리: 자동 버림 {result.discarded}개, "
            f"지움 {result.deleted}개, 남김 {result.kept}개 / "
            f"오래된 조회 집계 {result.views_deleted}건 지움 / "
            f"편집 호출 입출력 {result.calls_cleared}건 비움"
        )
