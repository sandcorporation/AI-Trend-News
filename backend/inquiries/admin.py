from typing import Any

from django.contrib import admin
from django.http import HttpRequest, HttpResponse
from sandcorp_kit.privacy import access
from sandcorp_kit.privacy.models import AccessLog

from core.admin_audit import AuditedModelAdmin
from inquiries.models import Inquiry


@admin.register(Inquiry)
class InquiryAdmin(AuditedModelAdmin):
    """읽기 전용. 영구실패 건을 보고 직접 처리한 뒤 지운다."""

    list_display = ("id", "created_at", "kind", "name_text", "status", "attempts", "last_error")
    list_filter = ("status", "kind")
    fields = (
        "status",
        "kind",
        "name_text",
        "company",
        "contact_text",
        "message",
        "attempts",
        "last_error",
        "sent_at",
        "created_at",
    )
    readonly_fields = fields

    # 이름·연락처가 화면에 나가는 두 길(목록·상세)은 접속기록(`kit_privacy` AccessLog)을
    # 남긴다(#274): 누가·언제·몇 건을 봤는지만 — 값은 없다. 행위자·접속지는 감사 문맥에서 온다.
    def changelist_view(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        response = super().changelist_view(request, extra_context)
        changelist = (getattr(response, "context_data", None) or {}).get("cl")
        if response.status_code == 200 and changelist is not None:
            rows = len(changelist.result_list)
            if rows:
                access.record(
                    AccessLog.Action.VIEW,
                    target_type="inquiries.Inquiry",
                    count=rows,
                    detail={"fields": ["name"]},
                )
        return response

    def change_view(
        self,
        request: HttpRequest,
        object_id: str,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        response = super().change_view(request, object_id, form_url, extra_context)
        if response.status_code == 200 and request.method == "GET":
            access.record(
                AccessLog.Action.VIEW,
                target_type="inquiries.Inquiry",
                target_id=object_id,
                detail={"fields": ["name", "contact"]},
            )
        return response

    @admin.display(description="이름")
    def name_text(self, obj: Inquiry) -> str:
        return obj.name_value

    @admin.display(description="연락처")
    def contact_text(self, obj: Inquiry) -> str:
        return obj.contact_value

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Inquiry | None = None) -> bool:
        return False
