"""创建（或更新）一个用户。

用法：python -m backend.scripts.create_user <username> <password> <role>
"""

import sys

from sqlalchemy import select

from backend.app.security import hash_password
from backend.db.models import Role, User
from backend.db.session import get_session_factory


def main() -> None:
    if len(sys.argv) != 4:
        print("用法: python -m backend.scripts.create_user <username> <password> <role>")
        raise SystemExit(1)
    username, password, role_name = sys.argv[1], sys.argv[2], sys.argv[3]
    try:
        role = Role(role_name)
    except ValueError:
        print(f"角色必须是 {[r.value for r in Role]}")
        raise SystemExit(1) from None

    session_factory = get_session_factory()
    with session_factory() as session:
        user = session.scalar(select(User).where(User.username == username))
        if user is None:
            user = User(username=username)
            session.add(user)
        user.hashed_password = hash_password(password)
        user.role = role
        session.commit()
        print(f"已创建/更新用户: {username} ({role.value})")


if __name__ == "__main__":
    main()
