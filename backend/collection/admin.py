from datetime import timedelta

from django.contrib import admin, messages
from django.db.models import Count, Q, QuerySet
from django.http import HttpRequest
from django.utils import timezone

from collection.models import FilterCall, Item, Source
from core.admin_audit import AuditedModelAdmin
from services import collection as collection_svc
from services import sources as sources_svc


@admin.register(Source)
class SourceAdmin(AuditedModelAdmin):
    list_display = (
        "name",
        "kind",
        "enabled",
        "last_collected_at",
        "last_succeeded",
        "consecutive_failures",
        "filtered_7d",
    )
    list_filter = ("kind", "enabled")
    readonly_fields = (
        "last_collected_at",
        "last_result",
        "last_succeeded",
        "consecutive_failures",
    )
    actions = ["disable_sources"]

    def get_queryset(self, request: HttpRequest) -> QuerySet[Source]:
        since = timezone.now() - timedelta(days=7)
        qs: QuerySet[Source] = (
            super()
            .get_queryset(request)
            .annotate(
                _filtered_7d=Count(
                    "items",
                    filter=Q(items__status=Item.Status.FILTERED, items__collected_at__gte=since),
                )
            )
        )
        return qs

    @admin.display(description="7일 걸러냄", ordering="_filtered_7d")
    def filtered_7d(self, obj: Source) -> int:
        return int(getattr(obj, "_filtered_7d", 0))

    @admin.action(description="선택한 소스 끄기", permissions=["change"])
    def disable_sources(self, request: HttpRequest, queryset: QuerySet[Source]) -> None:
        n = 0
        for source_id in list(queryset.filter(enabled=True).values_list("pk", flat=True)):
            sources_svc.set_source_enabled(source_id, False)
            n += 1
        self.message_user(request, f"소스 {n}건을 껐습니다.", messages.SUCCESS)


@admin.register(Item)
class ItemAdmin(AuditedModelAdmin):
    list_display = (
        "title",
        "source",
        "published_at",
        "collected_at",
        "status",
        "filter_reason",
        "ai_verdict",
        "ai_reason",
        "has_image",
    )
    list_filter = ("status", "ai_verdict", "source")
    search_fields = ("title", "url")
    actions = ["revive_filtered"]

    def has_revive_permission(self, request: HttpRequest) -> bool:
        """액션 권한. 폼은 읽기 전용이라 `has_change_permission`과 따로 `change_item`을 본다."""
        return request.user.has_perm("collection.change_item")

    @admin.action(description="되살리기(걸러냄 → 미처리)", permissions=["revive"])
    def revive_filtered(self, request: HttpRequest, queryset: QuerySet[Item]) -> None:
        filtered = queryset.filter(status=Item.Status.FILTERED)
        n = sum(
            collection_svc.revive_item(pk) for pk in list(filtered.values_list("pk", flat=True))
        )
        self.message_user(request, f"{n}건을 되살렸습니다.", messages.SUCCESS)

    date_hierarchy = "collected_at"

    @admin.display(boolean=True, description="이미지")
    def has_image(self, obj: Item) -> bool:
        return bool(obj.image_url)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Item | None = None) -> bool:
        return False


@admin.register(FilterCall)
class FilterCallAdmin(AuditedModelAdmin):
    """수집 AI 판별(#160) 호출 기록. 비용은 편집 월 예산 합계에 들어간다."""

    list_display = (
        "created_at",
        "source",
        "mode",
        "model",
        "status",
        "items",
        "out_count",
        "input_tokens",
        "output_tokens",
        "cost_usd",
        "error",
    )
    list_filter = ("status", "mode", "model")
    date_hierarchy = "created_at"

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: FilterCall | None = None) -> bool:
        return False
