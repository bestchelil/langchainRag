"""创建（或更新）一个用户。

用法：python -m backend.scripts.create_user <username> <role> [--password-stdin]
不传 --password-stdin 时通过 getpass 交互输入密码；兼容旧 username password role 参数。
"""

import argparse
import getpass
import sys

from sqlalchemy import select

from backend.app.security import hash_password
from backend.db.models import Role, User
from backend.db.session import get_session_factory


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username")
    parser.add_argument("password_or_role", help="角色；旧格式中为密码")
    parser.add_argument("legacy_role", nargs="?", choices=[r.value for r in Role])
    parser.add_argument("--password-stdin", action="store_true", help="从标准输入读取一行密码")
    args = parser.parse_args()
    username = args.username
    if args.legacy_role is not None:
        if args.password_stdin:
            parser.error("旧密码位置参数不能与 --password-stdin 同时使用")
        password = args.password_or_role
        role_name = args.legacy_role
    else:
        role_name = args.password_or_role
        if role_name not in [r.value for r in Role]:
            parser.error(f"角色必须是 {[r.value for r in Role]}")
        password = sys.stdin.readline().rstrip("\r\n") if args.password_stdin else getpass.getpass()
    if not password:
        parser.error("密码不能为空")
    role = Role(role_name)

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
