from django.db import models

from inquiries.fields import TolerantEncryptedField


class Inquiry(models.Model):
    """portfolio로 전달하기 전/실패한 문의 한 건(GLOSSARY: 문의). 보낸 건은 바로 지운다(ADR 0003).

    개인정보라 로그에 내용·연락처를 남기지 않는다.

    이름·연락처는 봉인 열(`name_enc`·`contact_enc`, 키트 필드 암호화)에 둔다(#274). 옛 평문 열
    `name`·`contact`는 되돌릴 수 있게 남겨 두었고(설정 `INQUIRY_PLAINTEXT_MIRROR`) 후속에서 지운다 —
    읽을 때는 `name_value`·`contact_value`(봉인 우선, 비면 평문)를 쓴다.
    """

    class Kind(models.TextChoices):
        INQUIRY = "문의", "문의"
        PROPOSAL = "제안", "제안"

    class Status(models.TextChoices):
        PENDING = "pending", "대기"
        SENT = "sent", "보냄"
        FAILED = "failed", "영구실패"

    name = models.CharField("이름", max_length=50)
    company = models.CharField("회사", max_length=100, blank=True)
    contact = models.CharField("연락처", max_length=200)
    message = models.TextField("내용", max_length=5000)
    name_enc = TolerantEncryptedField(
        "이름(봉인)", blank=True, default="", db_default="", editable=False
    )
    contact_enc = TolerantEncryptedField(
        "연락처(봉인)", blank=True, default="", db_default="", editable=False
    )
    kind = models.CharField("종류", max_length=10, choices=Kind.choices, default=Kind.INQUIRY)
    status = models.CharField("상태", max_length=10, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveIntegerField("시도 횟수", default=0)
    last_error = models.CharField("마지막 오류", max_length=200, blank=True)
    sent_at = models.DateTimeField("보낸 시각", null=True, blank=True)
    created_at = models.DateTimeField("생성 시각", auto_now_add=True)

    class Meta:
        verbose_name = "문의 대기열"
        verbose_name_plural = "문의 대기열"
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"문의 {self.pk} ({self.get_status_display()})"

    @property
    def name_value(self) -> str:
        """이름. 봉인 열이 비었거나 풀 수 없으면(옛 행·키 문제) 옛 평문 열."""
        return self.name_enc or self.name

    @property
    def contact_value(self) -> str:
        return self.contact_enc or self.contact


class SubmitAttempt(models.Model):
    """IP별 요청 제한용 기록. 워커끼리 공유하려고 DB에 둔다. 오래된 것은 제출 때 지운다."""

    ip = models.CharField(max_length=64)
    at = models.DateTimeField()

    class Meta:
        indexes = [models.Index(fields=["ip", "at"])]

    def __str__(self) -> str:
        return f"{self.ip} {self.at:%H:%M}"
