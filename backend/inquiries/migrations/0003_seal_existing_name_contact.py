"""데이터 마이그레이션(#274): 기존 문의 행의 이름·연락처를 봉인 열로 복사한다.

옛 평문 열은 그대로 둔다 — 되돌리기(`migrate inquiries 0001`)가 데이터를 잃지 않는다
(0002의 되돌리기가 봉인 열만 버린다). 키가 없거나 틀리면 여기서 멈춘다
(마이그레이션 전체가 롤백된다).
"""

from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

from inquiries.sealing import seal_unsealed


def seal(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    result = seal_unsealed(apps.get_model("inquiries", "Inquiry"))
    if not result.ok:
        raise RuntimeError(
            f"이미 봉인된 문의 {result.rows_unreadable}건을 풀 수 없다 — "
            "KIT_ENCRYPTION_KEYS(복구 키 포함)를 확인한 뒤 다시 돌린다. 아무 것도 덮어쓰지 않았다."
        )


class Migration(migrations.Migration):
    dependencies = [("inquiries", "0002_sealed_name_contact")]

    operations = [migrations.RunPython(seal, migrations.RunPython.noop)]
