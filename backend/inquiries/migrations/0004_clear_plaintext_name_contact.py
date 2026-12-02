"""데이터 마이그레이션(#276, 배포 1): 문의 옛 평문 열 `name`·`contact`의 값을 비운다.

새 행은 이미 봉인 열에만 쓴다. 열 자체는 배포 중 옛 코드가 도는 동안 필요해서 남기고,
삭제는 다음 배포(contract)다. 봉인 열이 빈데 평문이 남은 행이 있으면 아무 것도 비우지 않고
멈춘다(평문을 잃는 길이 없다 — 마이그레이션 전체가 롤백된다). 되돌리기는 noop: 비운 평문은
복원하지 않는다(봉인 열에서 읽는다).
"""

from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor

# 앱 코드를 import한다 — `clear_plaintext`의 동작을 바꾸면 이 마이그레이션도 바뀐다(시험이 고정).
from inquiries.sealing import clear_plaintext


def clear(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    clear_plaintext(apps.get_model("inquiries", "Inquiry"))


class Migration(migrations.Migration):
    dependencies = [("inquiries", "0003_seal_existing_name_contact")]

    operations = [migrations.RunPython(clear, migrations.RunPython.noop)]
