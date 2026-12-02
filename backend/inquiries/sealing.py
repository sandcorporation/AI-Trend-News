"""문의 이름·연락처를 봉인 열로 옮기고 평문 열을 비운다(#274·#276).

마이그레이션 0003(봉인)·0004·0005(비우기)가 쓴다. 함수는 **이력 모델**을 받아 `name`·`contact`·
`*_enc`를 속성으로만 읽으므로, 지금 모델에 평문 필드가 없어도(0005 뒤) 마이그레이션이 처음부터 돈다.
(2b의 열 삭제 마이그레이션은 이력 모델에도 필드가 없어 이 함수를 못 쓴다 —
열 이름을 SQL로 직접 검사한다.)

규칙(복호 불능 위험을 막는다):
- 옛 평문 열은 **읽기만** 한다(비우는 일은 `clear_plaintext`, 마이그레이션 0004·0005).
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


class PlaintextNotSealed(RuntimeError):
    """봉인 열이 빈데 평문이 남은 행이 있다 — 비우면 값을 잃는다."""


def clear_plaintext(model: type[models.Model]) -> int:
    """옛 평문 열(`name`·`contact`)을 빈 값으로 비우고 비운 행 수를 돌려준다(#276).

    평문이 있는데 짝인 봉인 열이 비었거나 풀 수 없거나(`Unreadable`) 평문과 다른 행이 하나라도
    있으면 **아무 것도 비우지 않고** `PlaintextNotSealed`를 올린다 — 평문을 잃는 길이 없다.
    여러 번 돌려도 같다.
    """
    rows: list[tuple[int, list[str]]] = []
    unsealed: list[int] = []
    last_pk = 0
    while True:
        batch = list(model._default_manager.filter(pk__gt=last_pk).order_by("pk")[:BATCH])
        if not batch:
            break
        last_pk = batch[-1].pk
        for row in batch:
            held = [plain for plain, _ in _PAIRS if getattr(row, plain)]
            if not held:
                continue
            # 봉인 값이 있고 평문과 같아야 비운다(다르면 평문이 유일한 사본일 수 있다).
            if all(getattr(row, f"{plain}_enc") == getattr(row, plain) for plain in held):
                rows.append((row.pk, held))
            else:
                unsealed.append(row.pk)
    if unsealed:
        raise PlaintextNotSealed(
            f"봉인되지 않았거나 평문과 다른 값이 남은 문의 {len(unsealed)}건(id {unsealed[:10]}) — "
            "비우면 값을 잃는다. 키를 확인하고 `manage.py seal_inquiries`를 먼저 돌린다. "
            "아무 것도 비우지 않았다."
        )
    for pk, held in rows:
        model._default_manager.filter(pk=pk).update(**dict.fromkeys(held, ""))
    return len(rows)
