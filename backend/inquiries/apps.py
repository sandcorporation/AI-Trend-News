from django.apps import AppConfig


class InquiriesConfig(AppConfig):
    name = "inquiries"
    verbose_name = "문의 전송 대기열"

    def ready(self) -> None:
        from inquiries.retention import register_policies

        register_policies()
