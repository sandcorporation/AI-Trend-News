from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.loader import MigrationLoader

from inquiries.sealing import seal_unsealed

# 평문 열이 아직 있는 마지막 상태(0005가 지운다). 이력 모델로 읽어 지금 모델에 평문 필드가
# 없어도 돈다.
LAST_WITH_PLAINTEXT = ("inquiries", "0004_clear_plaintext_name_contact")


class Command(BaseCommand):
    help = (
        "평문 열에만 이름·연락처가 있는 문의 행을 봉인 열로 옮긴다(여러 번 돌려도 같다). "
        "마이그레이션 0005가 「봉인되지 않은 평문이 남았다」로 멈췄을 때 쓴다 — "
        "평문 열이 이미 지워졌으면 할 일이 없다."
    )

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django 명령 서명
        with connection.cursor() as cursor:
            columns = {
                c.name
                for c in connection.introspection.get_table_description(cursor, "inquiries_inquiry")
            }
        if not {"name", "contact"} <= columns:
            self.stdout.write("평문 열이 이미 없다(마이그레이션 0005) — 옮길 것이 없다")
            return
        state = MigrationLoader(connection).project_state(LAST_WITH_PLAINTEXT)
        result = seal_unsealed(state.apps.get_model("inquiries", "Inquiry"))
        self.stdout.write(
            f"문의 봉인: 옮김 {result.rows_sealed}건, 풀 수 없음 {result.rows_unreadable}건"
        )
        if not result.ok:
            raise CommandError(
                "이미 봉인된 값을 풀 수 없는 행이 있다 — 키를 확인한다(덮어쓰지 않음)"
            )
