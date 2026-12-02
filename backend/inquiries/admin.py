from django.contrib import admin
from django.http import HttpRequest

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
