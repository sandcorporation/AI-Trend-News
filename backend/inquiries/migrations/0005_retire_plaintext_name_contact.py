"""마이그레이션(#276, 배포 2a): 문의 평문 열 `name`·`contact`를 코드·상태에서 걷고 DB 열은 남긴다.

배포 1 이미지(옛 이미지)의 모델은 두 열을 NOT NULL·`db_default` 없이 선언해서, 열이 사라진
DB에서는 INSERT·SELECT가 1054로 실패한다. 배포 틈·헬스 실패 자동 롤백·`ROLLBACK_SHA`가 그
이미지로 돌아갈 수 있으므로 열 삭제는 2b(다음 배포)로 미룬다. 이 파일의 순서:

1. `RunPython` — 남은 평문을 다시 검사한다(0004는 한 번만 돌아 이미지 교체 전·롤백 뒤 옛 이미지가
   쓴 행이 남을 수 있다). 봉인 안 됐거나 봉인 값과 다른 행이 있으면 아무 것도 비우지 않고 멈춘다.
   아니면 비운다.
2. `AlterField` ×2 — DB 열에 `DEFAULT ''`를 준다. 새 코드는 열을 몰라 INSERT에 넣지 않는다.
3. `SeparateDatabaseAndState` — 상태에서만 필드를 지운다(DB 열은 그대로). 옛 이미지는 열이 있어
   그대로 돈다.

`RunPython`은 이력 모델(`apps.get_model`)로 읽는다. 되돌리기: 1은 noop, 2는 기본값만, 3은 상태만
되돌린다 — DB 데이터는 어느 쪽도 건드리지 않는다. 열 삭제(2b)는 다음 PR: 한 `ALTER`로 두 열을
지우는 `RunSQL` + 앞의 남은 평문 0 검사 + `# sandcorp: destructive-ok — <이유>`
(`docs/ops/personal-data.md`).
"""

from django.apps.registry import Apps
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

# 앱 코드를 import한다 — 함수는 이력 모델의 `name`·`contact`만 읽는다(`inquiries/sealing.py`는
# 이 마이그레이션들이 쓰는 동안 남겨 둔다).
from inquiries.sealing import clear_plaintext


def clear(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    clear_plaintext(apps.get_model("inquiries", "Inquiry"))


class Migration(migrations.Migration):
    dependencies = [("inquiries", "0004_clear_plaintext_name_contact")]

    operations = [
        migrations.RunPython(clear, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="inquiry",
            name="name",
            field=models.CharField(db_default="", max_length=50, verbose_name="이름"),
        ),
        migrations.AlterField(
            model_name="inquiry",
            name="contact",
            field=models.CharField(db_default="", max_length=200, verbose_name="연락처"),
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveField(model_name="inquiry", name="name"),
                migrations.RemoveField(model_name="inquiry", name="contact"),
            ]
        ),
    ]
