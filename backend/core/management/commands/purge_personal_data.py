from typing import Any

from django.core.management.base import BaseCommand, CommandError
from sandcorp_kit.audit.context import audit_context
from sandcorp_kit.core.ops import system_principal

from services import personal_data


class Command(BaseCommand):
    help = (
        "보관 기간이 지난 개인정보를 파기한다: 문의(접수 1년)·제출 시도 기록(90일)·접속기록(1년). "
        "--dry-run은 아무 것도 지우지 않고 건수만 센다."
    )

    def add_arguments(self, parser: Any) -> None:  # noqa: ANN401 - argparse
        parser.add_argument("--dry-run", action="store_true", help="지우지 않고 건수만 센다")

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django 명령 서명
        dry_run = bool(options["dry_run"])
        # 행위자는 `system`·`via=cli` — 스케줄러가 `call_command`로 불러도 같다.
        with audit_context(system_principal("foresight:purge_personal_data", "cli")):
            try:
                result = personal_data.prune(dry_run=dry_run)
            except personal_data.LedgerNotReady as error:
                raise CommandError(f"{error} — 아무 것도 지우지 않았다") from error
        verb = "파기 대상" if dry_run else "파기"
        self.stdout.write(
            f"개인정보 {verb}: 문의 {result.inquiries}건 / 제출 시도 {result.submit_attempts}건 / "
            f"접속기록 {result.access_logs}건"
        )
