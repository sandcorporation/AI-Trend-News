"""마이그레이션(#276, 배포 2): 문의 옛 평문 열 `name`·`contact`를 지운다.

같은 파일 안 순서가 안전 장치다: ① `RunPython`이 남은 평문을 다시 검사하고(0004는 한 번만 돌아
migrate 뒤 이미지 교체 전·롤백 뒤에 옛 이미지가 쓴 행이 남을 수 있다) 봉인 안 된 행이나 봉인 값과
다른 행이 있으면 아무 것도 지우지 않고 멈춘다 ② 그 뒤에 열을 지운다. MySQL은 DDL이 트랜잭션이
아니라, ①이 실패하면 ②는 시작하지 않는다.

`RunPython`은 이력 모델(`apps.get_model`)로 읽으므로 현재 모델에서 필드가 없어도 돈다. 되돌리기:
`RunPython`은 noop, `RemoveField`는 열을 빈 값으로 다시 만든다(값은 덤프에서만 복원된다).
"""

from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

# sandcorp: destructive-ok — 배포 1(#279)이 평문 쓰기·읽기를 걷고 0004가 값을 비웠다(봉인 열이 원본)
# 앱 코드를 import한다 — 함수는 이력 모델의 `name`·`contact`만 읽는다(`inquiries/sealing.py`는
# 이 마이그레이션들이 쓰는 동안 남겨 둔다).
from inquiries.sealing import clear_plaintext


def clear(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    clear_plaintext(apps.get_model("inquiries", "Inquiry"))


class Migration(migrations.Migration):
    dependencies = [("inquiries", "0004_clear_plaintext_name_contact")]

    operations = [
        migrations.RunPython(clear, migrations.RunPython.noop),
        migrations.RemoveField(model_name="inquiry", name="name"),
        migrations.RemoveField(model_name="inquiry", name="contact"),
    ]
