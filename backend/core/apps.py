from typing import Any

from django.apps import AppConfig
from django.db.models.signals import post_migrate


def _seed_kit_owner(using: str = "default", **_: Any) -> None:
    """`migrate` 끝에 소유자 키트 신원을 보장한다(소유자 사용자가 아직 없으면 아무것도 안 함)."""
    from django.db import connections
    from sandcorp_kit.audit.context import audit_context
    from sandcorp_kit.auth.models import FederatedSubject
    from sandcorp_kit.core.models import Membership
    from sandcorp_kit.core.ops import system_principal
    from sandcorp_kit.perm.models import Role, RoleAssignment

    from core.kit_seed import seed_owner

    tables = {m._meta.db_table for m in (FederatedSubject, Membership, Role, RoleAssignment)}
    if not tables <= set(connections[using].introspection.table_names()):
        return  # `migrate core`처럼 키트 표가 아직 없는 부분 적용
    with audit_context(system_principal("foresight:seed_owner", "cli")):
        seed_owner()


class CoreConfig(AppConfig):
    name = "core"

    def ready(self) -> None:
        # 소유자 검사를 키트 토큰 검증에 등록한다(요청 경로·admin 로그인 콜백이 같은 검증을 쓴다).
        from core import kit_owner_check  # noqa: F401

        post_migrate.connect(_seed_kit_owner, sender=self, dispatch_uid="core.kit_seed")
