"""시험 DB를 마이그레이션 없이 덤프에서 세운다(CI 기법 A3, MySQL 판).

MySQL에는 `CREATE DATABASE … TEMPLATE`이 없다. 대신 마이그레이션을 끝낸 시험 DB(스키마와
마이그레이션·`post_migrate`가 넣은 행)를 `mysqldump`로 한 번 뜨고, 같은 입력(마이그레이션·락·
설정·이미지)의 다음 실행은 빈 시험 DB를 만들어 덤프를 읽어 넣는다. 그다음 Django는 `keepdb`로
마이그레이션이 이미 적용된 DB를 본다.

환경 변수(없으면 아무 일도 하지 않는다 — 로컬 기본은 평소 길):
- `NEWS_TEST_DB_DUMP`: 덤프 파일 경로. 파일이 있으면 읽어 넣고, 없고 `NEWS_TEST_DB_DUMP_WRITE=1`이면
  만들어 둔다.
- `NEWS_TEST_DB_ADMIN_PASSWORD`: 덤프를 뜰 root 비밀번호(mysqldump 26은 앱 사용자에게 없는 권한 —
  FLUSH TABLES·마스킹 정책 읽기 — 을 쓴다).
- `NEWS_TEST_DB_EXEC`: mysql 클라이언트 앞에 붙일 명령(CI는 `docker exec -i db`).
  비면 호스트의 클라이언트.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path
from typing import Any


def dump_path() -> Path | None:
    value = os.environ.get("NEWS_TEST_DB_DUMP", "")
    return Path(value) if value else None


def _client(program: str, db: dict[str, Any], *, admin: bool = False) -> list[str]:
    prefix = shlex.split(os.environ.get("NEWS_TEST_DB_EXEC", ""))
    user, password = db["USER"], db["PASSWORD"]
    if admin and os.environ.get("NEWS_TEST_DB_ADMIN_PASSWORD"):
        user, password = "root", os.environ["NEWS_TEST_DB_ADMIN_PASSWORD"]
    args = [program, f"-u{user}", f"-p{password}", f"-h{db['HOST']}"]
    if not prefix:  # 호스트의 클라이언트는 포트도 쓴다(컨테이너 안은 3306 그대로)
        args.append(f"-P{db['PORT']}")
    return [*prefix, *args]


def restore(db: dict[str, Any], test_name: str, path: Path) -> None:
    """빈 시험 DB를 만들고 덤프를 읽어 넣는다. 콜레이션은 settings의 TEST와 같다."""
    test = db["TEST"]
    create = (
        f"DROP DATABASE IF EXISTS `{test_name}`; CREATE DATABASE `{test_name}` "
        f"CHARACTER SET {test['CHARSET']} COLLATE {test['COLLATION']}"
    )
    subprocess.run([*_client("mysql", db), "-e", create], check=True, capture_output=True)
    with path.open("rb") as source:
        subprocess.run(
            [*_client("mysql", db), test_name], stdin=source, check=True, capture_output=True
        )


def dump(db: dict[str, Any], test_name: str, path: Path) -> None:
    """마이그레이션을 끝낸 시험 DB를 뜬다(시험이 아직 행을 만들기 전에 부른다)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    command = [
        *_client("mysqldump", db, admin=True),
        "--no-tablespaces",
        "--skip-comments",
        "--single-transaction",
        "--skip-lock-tables",
        "--hex-blob",
        "--set-gtid-purged=OFF",
        "--no-create-db",
        test_name,
    ]
    with tmp.open("wb") as out:
        subprocess.run(command, stdout=out, check=True, stderr=subprocess.PIPE)
    tmp.replace(path)  # 반쯤 쓴 파일이 캐시에 남지 않게


def drop(db: dict[str, Any], test_name: str) -> None:
    subprocess.run(
        [*_client("mysql", db), "-e", f"DROP DATABASE IF EXISTS `{test_name}`"],
        check=False,
        capture_output=True,
    )
