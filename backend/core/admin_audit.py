"""admin 쓰기 감사 믹스인(#250 티켓 4): 앱의 모든 `ModelAdmin`이 이것을 상속한다.

장고가 부르는 저장·삭제 입구 네 개(`save_model`·`delete_model`·`delete_queryset`·
`save_formset`)는 이 믹스인이 **소유**한다. 하위 클래스가 입구를 직접 고치면 MRO에서 믹스인보다
먼저 잡혀 감사가 빠지므로(`ArticleAdmin.save_model`이 `super()`를 안 불렀던 것처럼), 하위 클래스는
입구 대신 훅(`perform_save`·`perform_delete`·`perform_delete_queryset`·`after_save_formset`)을
고친다. 입구를 재정의하면 import 시점에 `TypeError`라 서버가 아예 뜨지 않는다.

이벤트에는 **필드 이름과 id만** 있다(`form.changed_data`, `obj.pk`). 값은 읽지 않는다.
`response_action`은 `transaction.atomic()`으로 감싼다 — 장고는 액션을 트랜잭션으로 묶지 않아
중간에 실패하면 일부 행만 바뀌고 이벤트가 어긋난다.
"""

from typing import Any

from django.contrib import admin
from django.db import transaction
from django.http import HttpRequest, HttpResponse

from services.audit import audit_write

ENTRY_POINTS = ("save_model", "delete_model", "delete_queryset", "save_formset")


class AuditedModelAdmin(admin.ModelAdmin):  # type: ignore[type-arg]  # 런타임에 제네릭 아님
    audit_resource: str = ""
    """`target_type`·이벤트 이름 앞부분. 비면 `model._meta.model_name`."""
    audit_delete_via_service: bool = False
    """삭제 훅이 서비스(자기 이벤트를 남김)를 부르면 참 — 믹스인이 `.delete`를 또 쓰지 않는다."""

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        for name in ENTRY_POINTS:
            if name in cls.__dict__:
                hook = {
                    "save_model": "perform_save",
                    "delete_model": "perform_delete",
                    "delete_queryset": "perform_delete_queryset",
                    "save_formset": "after_save_formset",
                }[name]
                raise TypeError(
                    f"{cls.__name__}.{name}은(는) AuditedModelAdmin이 소유한다 — "
                    f"`{hook}`를 고치세요."
                )

    @property
    def _resource(self) -> str:
        return self.audit_resource or self.model._meta.model_name or ""

    # --- 하위 클래스가 고치는 훅 ---

    def perform_save(self, request: HttpRequest, obj: Any, form: Any, change: bool) -> None:
        super().save_model(request, obj, form, change)

    def perform_delete(self, request: HttpRequest, obj: Any) -> None:
        super().delete_model(request, obj)

    def perform_delete_queryset(self, request: HttpRequest, queryset: Any) -> None:
        super().delete_queryset(request, queryset)

    def after_save_formset(
        self, request: HttpRequest, form: Any, formset: Any, change: bool
    ) -> None:
        return None

    # --- 장고가 부르는 입구(소유) ---

    def save_model(self, request: HttpRequest, obj: Any, form: Any, change: bool) -> None:
        self.perform_save(request, obj, form, change)
        resource = self._resource
        if not change:
            audit_write(f"{resource}.create", resource, obj.pk, fields=form.changed_data)
        elif form.changed_data:  # 아무것도 안 바꾼 저장은 이벤트 없음
            audit_write(f"{resource}.update", resource, obj.pk, fields=form.changed_data)

    def delete_model(self, request: HttpRequest, obj: Any) -> None:
        pk = obj.pk
        self.perform_delete(request, obj)
        if not self.audit_delete_via_service:
            audit_write(f"{self._resource}.delete", self._resource, pk)

    def delete_queryset(self, request: HttpRequest, queryset: Any) -> None:
        ids = list(queryset.values_list("pk", flat=True))
        self.perform_delete_queryset(request, queryset)
        if not self.audit_delete_via_service:
            for pk in ids:
                audit_write(f"{self._resource}.delete", self._resource, pk)

    def save_formset(self, request: HttpRequest, form: Any, formset: Any, change: bool) -> None:
        # 인라인 삭제는 지운 뒤 pk가 None이 되므로 먼저 모은다.
        removed = [f.instance.pk for f in formset.deleted_forms if f.instance.pk is not None]
        super().save_formset(request, form, formset, change)
        child = formset.model._meta.model_name
        for obj in formset.new_objects:
            audit_write(f"{child}.create", child, obj.pk)
        for obj, changed in formset.changed_objects:
            audit_write(f"{child}.update", child, obj.pk, fields=changed)
        for pk in removed:
            audit_write(f"{child}.delete", child, pk)
        self.after_save_formset(request, form, formset, change)

    def response_action(
        self, request: HttpRequest, queryset: Any, *args: Any, **kwargs: Any
    ) -> HttpResponse | None:
        with transaction.atomic():
            return super().response_action(request, queryset, *args, **kwargs)
