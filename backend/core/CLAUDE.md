# backend/core

고치기 전에 해당 줄의 문서를 읽는다.

| 고치는 것 | 읽는 문서 |
| --- | --- |
| `public.py`·`shell.py`·`vite.py`·`api.py`·`templates/`·`static/`·`fonts/`·`korean.py` | `docs/design/public-site.md` (`api.py`의 `/api/health`는 `docs/ops/runtime.md`) |
| `/contact` 폼 | `docs/design/inquiries.md` |
| `/predictions` | `docs/design/articles.md` 「전망 기록표」 |
| `admin_api.py`·`admin_schemas.py` | `docs/design/articles.md` 「관리 기능」 |
| `auth_adapter.py`·`kit_*.py`·`admin_audit.py`·`apps.py`·`management/`의 `seed_kit_owner` | `docs/design/auth.md` |
| `models.py`의 `RuntimeSetting`·`Heartbeat`, `observability.py`, `management/` | `docs/ops/runtime.md` |
