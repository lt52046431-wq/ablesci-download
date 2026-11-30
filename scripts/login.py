import getpass
import sys
import warnings
from urllib.error import URLError

from service.http_session import HttpSession


def main():
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise SystemExit("请自己在本机终端运行此命令并输入科研通账号和密码。")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            email = getpass.getpass("科研通邮箱（输入隐藏）: ").strip()
            password = getpass.getpass("科研通密码（输入隐藏）: ")
        if not email or not password:
            raise SystemExit("邮箱或密码为空，已取消登录。")
        session = HttpSession(load_saved=False)
        session.login_with_password(email, password)
        session.save()
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        raise SystemExit("已取消登录。") from None
    except (PermissionError, ValueError) as error:
        raise SystemExit(str(error)) from None
    except URLError:
        raise SystemExit("连接科研通失败，请检查网络后再试。") from None
    print("登录成功。会话已保存到当前用户的本地数据目录。")


if __name__ == "__main__":
    main()
