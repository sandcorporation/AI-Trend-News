from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.loader import MigrationLoader

from inquiries.sealing import PlaintextNotSealed, clear_plaintext, seal_unsealed

# 평문 필드가 아직 있는 마지막 상태(0005가 상태에서 걷는다). 이력 모델로 읽으므로 지금 모델에
# 평문 필드가 없어도 DB 열이 남아 있는 동안(0006 전) 돈다.
LAST_WITH_PLAINTEXT = ("inquiries", "0004_clear_plaintext_name_contact")


def seal_and_clear(model: Any) -> tuple[int, int, int]:  # noqa: ANN401 - 이력 모델
    """봉인하고(평문만 있는 행) 평문을 비운다. (옮김, 풀 수 없음, 비움). 풀 수 없으면 안 비운다."""
    result = seal_unsealed(model)
    if not result.ok:
        return result.rows_sealed, result.rows_unreadable, 0
    return result.rows_sealed, 0, clear_plaintext(model)


class Command(BaseCommand):
    help = (
        "평문 열에만 이름·연락처가 있는 문의 행을 봉인 열로 옮기고, 봉인된 평문을 비운다"
        "(여러 번 돌려도 같다). 마이그레이션 0005·0006이 「평문이 남았다」로 멈췄을 때 쓴다. "
        "DB의 평문 열이 이미 지워졌으면(0006 뒤) 할 일이 없어 0건으로 끝난다."
    )

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django 명령 서명
        with connection.cursor() as cursor:
            columns = {
                c.name
                for c in connection.introspection.get_table_description(cursor, "inquiries_inquiry")
            }
        if not {"name", "contact"} <= columns:
            self.stdout.write("문의 봉인: 옮김 0건, 비움 0건 — 평문 열이 DB에 이미 없다")
            return
        state = MigrationLoader(connection).project_state(LAST_WITH_PLAINTEXT)
        try:
            sealed, unreadable, cleared = seal_and_clear(
                state.apps.get_model("inquiries", "Inquiry")
            )
        except PlaintextNotSealed as error:
            raise CommandError(str(error)) from error
        self.stdout.write(
            f"문의 봉인: 옮김 {sealed}건, 풀 수 없음 {unreadable}건, 평문 비움 {cleared}건"
        )
        if unreadable:
            raise CommandError(
                "이미 봉인된 값을 풀 수 없는 행이 있다 — 키를 확인한다(덮어쓰지 않음)"
            )
