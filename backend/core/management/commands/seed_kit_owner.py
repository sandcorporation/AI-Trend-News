from typing import Any

from django.core.management.base import BaseCommand

from core.kit_seed import seed_owner


class Command(BaseCommand):
    help = "소유자 1인의 키트 신원(FederatedSubject·Membership·owner 역할)을 멱등하게 보장한다."

    def handle(self, *args: Any, **options: Any) -> None:
        result = seed_owner()
        self.stdout.write(
            f"seed_kit_owner: federated={result.federated} "
            f"membership={result.membership} role={result.role}"
        )
