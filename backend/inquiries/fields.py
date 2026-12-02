"""문의의 봉인 열(#274) — 키트 `EncryptedField`에 「풀 수 없으면 읽기가 죽지 않는다」를 더한 것.

키트 `EncryptedField`는 DB에서 읽는 순간 값을 풀고, 키가 없거나 틀리면 `KitConfigError`
(`DecryptionFailed`)를 올린다. 그러면 문의 행을 읽는 모든 곳(admin 목록·재전송 주기·정리)이
한 건의 복호 불능으로 같이 죽는다.
이 필드는 풀지 못한 값을 `Unreadable`(빈 문자열처럼 거짓인 값)로 읽고, **다시 저장해도 봉인된 원문을
그대로 쓴다** — 풀지 못해서 빈 값으로 덮어써 지워지는 일이 없다. 읽는 쪽은 거짓이면 옛 평문 열로
넘어간다(`Inquiry.name_value`). 키는 로그에 남지 않고 키 id만 남는다.
"""

import logging
from collections.abc import Sequence

from sandcorp_kit.core.encfields import EncryptedField
from sandcorp_kit.core.errors import KitConfigError

logger = logging.getLogger("inquiries")


class Unreadable(str):
    """풀지 못한 봉인 값. 문자열로는 비어 있고(`""`), 원래 봉인 값은 `token`에 있다."""

    token: str

    def __new__(cls, token: str) -> Unreadable:
        self = super().__new__(cls, "")
        self.token = token
        return self


class TolerantEncryptedField(EncryptedField):
    def deconstruct(self) -> tuple[str, str, Sequence[object], dict[str, object]]:
        name, _, args, kwargs = super().deconstruct()
        return name, "inquiries.fields.TolerantEncryptedField", args, kwargs

    def from_db_value(
        self, value: str | None, expression: object, connection: object
    ) -> str | None:
        try:
            return super().from_db_value(value, expression, connection)
        except KitConfigError as error:  # 키 없음·모르는 키·바뀐 값(`DecryptionFailed`)
            # 키 id만 나간다 — 값·키 재료는 오류에도 없다.
            logger.error("문의 봉인 열을 풀지 못함 (%s)", error)
            return Unreadable(str(value))

    def get_prep_value(self, value: object) -> str | None:
        if isinstance(value, Unreadable):
            return value.token
        return super().get_prep_value(value)
