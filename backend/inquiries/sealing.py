"""문의 이름·연락처를 봉인 열로 옮긴다(#274).

마이그레이션 0003과 `manage.py seal_inquiries`가 같이 쓴다.

규칙(복호 불능 위험을 막는다):
- 옛 평문 열은 **읽기만** 한다. 지우거나 바꾸지 않는다(지우는 일은 후속 이슈).
- 봉인 열이 이미 차 있으면 건드리지 않는다. 차 있는데 풀 수 없는 것(`Unreadable` — 키가 없거나
  틀림)은 덮어쓰지 않고 세어서 알린다: 덮어쓰면 그 행의 봉인 값이 영영 사라진다.
- 봉인한 행은 저장 직후 다시 읽어 원래 값과 같은지 본다. 다르면 중단한다.
- 여러 번 돌려도 같다(이미 옮긴 행은 건너뜀).
"""

from dataclasses import dataclass

from django.db import models

from inquiries.fields import Unreadable

BATCH = 200
_PAIRS = (("name", "name_enc"), ("contact", "contact_enc"))


class SealMismatch(RuntimeError):
    """봉인한 값을 다시 읽었더니 원래 값과 다르다 — 키 묶음이 바뀌었다. 아무 것도 더 하지 않는다."""


@dataclass(frozen=True)
class SealResult:
    rows_sealed: int  # 봉인 열을 채운 행
    rows_unreadable: int  # 봉인 값이 이미 있는데 풀 수 없는 행(건드리지 않음)

    @property
    def ok(self) -> bool:
        return self.rows_unreadable == 0


def seal_unsealed(model: type[models.Model]) -> SealResult:
    """평문만 있는 행의 이름·연락처를 봉인 열에 채운다. `model`은 실제 모델이거나 이력 모델."""
    sealed = unreadable = 0
    last_pk = 0
    while True:
        batch = list(model._default_manager.filter(pk__gt=last_pk).order_by("pk")[:BATCH])
        if not batch:
            return SealResult(sealed, unreadable)
        last_pk = batch[-1].pk
        for row in batch:
            changed: list[str] = []
            blocked = False
            for plain_name, sealed_name in _PAIRS:
                current = getattr(row, sealed_name)
                plain = getattr(row, plain_name)
                if isinstance(current, Unreadable):
                    blocked = True
                elif not current and plain:
                    setattr(row, sealed_name, plain)
                    changed.append(sealed_name)
            unreadable += blocked
            if not changed:
                continue
            row.save(update_fields=changed)
            again = model._default_manager.get(pk=row.pk)
            for sealed_name in changed:
                plain_name = sealed_name.removesuffix("_enc")
                if getattr(again, sealed_name) != getattr(row, plain_name):
                    raise SealMismatch(f"문의 {row.pk}: 봉인한 {plain_name}을 다시 읽으면 다르다")
            sealed += 1
