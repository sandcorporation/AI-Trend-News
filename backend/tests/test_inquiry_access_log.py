"""문의 이름·연락처가 admin 화면에 나가는 길(목록·상세)은 접속기록을 남긴다(#274)."""

import json
from typing import Any

import pytest
from django.conf import settings
from django.test import Client
from sandcorp_kit.core.context import default_tenant, with_tenant
from sandcorp_kit.privacy import access
from sandcorp_kit.privacy.models import AccessLog

from inquiries.models import Inquiry

pytestmark = pytest.mark.django_db

ADMIN = "/" + settings.ADMIN_PATH.rstrip("/")
SECRET = ("접속이름", "reader@example.com")


def logs() -> list[AccessLog]:
    with with_tenant(default_tenant()):
        return list(AccessLog.objects.order_by("chain_seq"))


def make_inquiry() -> Inquiry:
    return Inquiry.objects.create(
        name_enc=SECRET[0], contact_enc=SECRET[1], name=SECRET[0], contact=SECRET[1], message="m"
    )


def test_detail_view_records_who_looked_without_any_value(owner_client: Client) -> None:
    row = make_inquiry()

    response = owner_client.get(f"{ADMIN}/inquiries/inquiry/{row.pk}/change/")

    assert response.status_code == 200
    assert SECRET[0] in response.content.decode()  # 화면에는 이름이 나간다
    (entry,) = logs()
    assert (entry.action, entry.target_type, entry.target_id) == (
        "view",
        "inquiries.Inquiry",
        str(row.pk),
    )
    assert entry.detail == {"fields": ["name", "contact"]}
    assert entry.user_id and entry.actor_kind
    dump = json.dumps(
        [entry.user_id, entry.actor_display, entry.reason, entry.detail, entry.target_id]
    )
    assert SECRET[0] not in dump and SECRET[1] not in dump


def test_list_view_records_the_row_count(owner_client: Client) -> None:
    make_inquiry()
    make_inquiry()

    response = owner_client.get(f"{ADMIN}/inquiries/inquiry/")

    assert response.status_code == 200
    (entry,) = logs()
    assert (entry.action, entry.count, entry.target_id) == ("view", 2, "")
    assert entry.detail == {"fields": ["name"]}


def test_an_empty_list_and_a_missing_row_record_nothing(owner_client: Client) -> None:
    assert owner_client.get(f"{ADMIN}/inquiries/inquiry/").status_code == 200
    assert owner_client.get(f"{ADMIN}/inquiries/inquiry/999999/change/").status_code in (200, 302)
    assert logs() == []


def test_the_access_log_chain_verifies(owner_client: Client) -> None:
    row = make_inquiry()
    owner_client.get(f"{ADMIN}/inquiries/inquiry/{row.pk}/change/")
    owner_client.get(f"{ADMIN}/inquiries/inquiry/")

    with with_tenant(default_tenant()):
        count, broken = access.verify()
    assert (count, broken) == (2, None)


def test_anonymous_admin_access_records_nothing(client: Client) -> None:
    row = make_inquiry()
    response: Any = client.get(f"{ADMIN}/inquiries/inquiry/{row.pk}/change/")
    assert response.status_code in (302, 404)
    assert logs() == []
