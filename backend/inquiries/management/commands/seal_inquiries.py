from typing import Any

from django.core.management.base import BaseCommand, CommandError

from inquiries.models import Inquiry
from inquiries.sealing import seal_unsealed


class Command(BaseCommand):
    help = (
        "평문 열에만 이름·연락처가 있는 문의 행을 봉인 열로 옮긴다(여러 번 돌려도 같다). "
        "배포 중에 옛 코드가 쓴 행을 마저 옮길 때 쓴다."
    )

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django 명령 서명
        result = seal_unsealed(Inquiry)
        self.stdout.write(
            f"문의 봉인: 옮김 {result.rows_sealed}건, 풀 수 없음 {result.rows_unreadable}건"
        )
        if not result.ok:
            raise CommandError(
                "이미 봉인된 값을 풀 수 없는 행이 있다 — 키를 확인한다(덮어쓰지 않음)"
            )
