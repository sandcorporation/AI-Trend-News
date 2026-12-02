from typing import Any

from django.core.management.base import BaseCommand
from sandcorp_kit.audit.context import audit_context
from sandcorp_kit.core.ops import system_principal

from core.kit_seed import seed_owner


class Command(BaseCommand):
    help = "소유자 1인의 키트 신원(FederatedSubject·Membership·owner 역할)을 멱등하게 보장한다."

    def handle(self, *args: Any, **options: Any) -> None:
        with audit_context(system_principal("foresight:seed_owner", "cli")):
            result = seed_owner()
        self.stdout.write(
            f"seed_kit_owner: federated={result.federated} "
            f"membership={result.membership} role={result.role}"
        )
