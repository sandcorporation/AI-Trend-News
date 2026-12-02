"""마이그레이션(#276, 배포 2b): 문의 평문 열 `name`·`contact`를 DB에서 지운다.

2a(0005)가 상태에서 필드를 걷고 열에 `DEFAULT ''`를 줬다. 여기서 열을 지운다. 이력 모델에 필드가
없으므로 SQL로 직접 다룬다:

1. `RunPython` — 두 열에 값이 남은 행이 하나라도 있으면(2a 뒤 옛 이미지가 쓴 행) 아무 것도
   지우지 않고 멈춘다. 값은 오류에 싣지 않고 행 id만 싣는다. 복구는 `manage.py seal_inquiries`
   (봉인하고 평문을 비운다)를 돌린 뒤 다시 migrate.
2. `RunSQL` — 한 `ALTER`로 두 열을 지운다(상태 변경 없음: 상태는 2a가 이미 지웠다). MySQL DDL은
   트랜잭션이 아니라 1이 실패하면 2는 시작하지 않는다.

되돌리기: 1은 noop, 2는 두 열을 `varchar NOT NULL DEFAULT ''`로 다시 만든다 — **값은 돌아오지
않는다**(봉인 열이 원본이고 옛 평문은 덤프에서만). 열이 돌아오면 2a 이미지(0005 상태)도
배포 1 이미지도 돈다.
"""

from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

# sandcorp: destructive-ok — 2a(#281)가 코드·상태에서 걷고 0004·0005가 값을 비웠다(봉인 열이 원본)


def ensure_plaintext_is_empty(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT id FROM inquiries_inquiry WHERE name <> '' OR contact <> '' ORDER BY id"
        )
        left = [row[0] for row in cursor.fetchall()]
    if left:
        raise RuntimeError(
            f"평문 열에 값이 남은 문의 {len(left)}건(id {left[:10]}) — 지우면 값을 잃는다. "
            "`manage.py seal_inquiries`로 봉인하고 평문을 비운 뒤 다시 돌린다. "
            "아무 것도 지우지 않았다."
        )


class Migration(migrations.Migration):
    dependencies = [("inquiries", "0005_retire_plaintext_name_contact")]

    operations = [
        migrations.RunPython(ensure_plaintext_is_empty, migrations.RunPython.noop),
        migrations.RunSQL(
            sql="ALTER TABLE inquiries_inquiry DROP COLUMN name, DROP COLUMN contact",
            reverse_sql=(
                "ALTER TABLE inquiries_inquiry "
                "ADD COLUMN name varchar(50) NOT NULL DEFAULT '', "
                "ADD COLUMN contact varchar(200) NOT NULL DEFAULT ''"
            ),
        ),
    ]
