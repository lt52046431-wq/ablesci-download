from __future__ import annotations

import json
import os
import tempfile
from http.cookiejar import MozillaCookieJar
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener

from bs4 import BeautifulSoup

from .state import STATE_DIR


ORIGIN = "https://www.ablesci.com"
SESSION_FILE = STATE_DIR / "session.cookies"


class LoginVerificationRequired(PermissionError):
    pass


class HttpSession:
    def __init__(self, cookie_file: Path = SESSION_FILE, *, load_saved: bool = True):
        self.cookies = MozillaCookieJar(str(cookie_file))
        if load_saved and cookie_file.is_file():
            self.cookies.load(ignore_discard=True)
        self.opener = build_opener(HTTPCookieProcessor(self.cookies))

    def save(self):
        target = Path(self.cookies.filename)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
            temp_path = Path(temp.name)
        try:
            self.cookies.save(str(temp_path), ignore_discard=True)
            os.replace(temp_path, target)
        finally:
            temp_path.unlink(missing_ok=True)

    def request(self, path, *, form=None, referer=None, ajax=False):
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("Expected an on-site path.")
        headers = {}
        if referer:
            headers["Referer"] = ORIGIN + referer
        if ajax:
            headers.update({"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"})
        if form is not None:
            headers["Origin"] = ORIGIN
        data = urlencode(form).encode() if form is not None else None
        return self.opener.open(Request(ORIGIN + path, data=data, headers=headers), timeout=45)

    def json(self, path, *, form=None, referer=None):
        with self.request(path, form=form, referer=referer, ajax=True) as response:
            if urlsplit(response.url).path == "/site/login" and path != "/site/login":
                raise PermissionError("科研通要求重新登录。")
            try:
                payload = json.load(response)
            except (UnicodeError, ValueError) as error:
                raise ValueError("科研通返回了无法识别的应答。") from error
        if not isinstance(payload, dict) or "code" not in payload:
            raise ValueError("科研通应答缺少结果代码。")
        return payload

    def page(self, path, *, protected=True):
        with self.request(path) as response:
            location = urlsplit(response.url)
            soup = BeautifulSoup(response.read(), "html.parser")
        if protected and (location.path == "/site/login" or soup.select_one('input[type="password"]')):
            raise PermissionError("科研通要求登录后访问。")
        return soup

    def signed_in(self):
        try:
            page = self.page("/my/assist-my")
        except PermissionError:
            return False
        return any(
            "标题" in cell.get_text(strip=True)
            for cell in page.select("table th, table tr:first-child td")
        )

    def login_with_password(self, email: str, password: str):
        login_path = "/site/login"
        page = self.page(login_path, protected=False)
        param = page.select_one('meta[name="csrf-param"][content]')
        token = page.select_one('meta[name="csrf-token"][content]')
        if not param or not token or not param["content"] or not token["content"]:
            raise ValueError("科研通登录页缺少表单验证字段。")
        field_name = param["content"]
        result = self.json(login_path, form={
            "email": email, "password": password, "remember": "1", field_name: token["content"],
        }, referer=login_path)
        if str(result["code"]) != "0":
            message = str(result.get("msg") or "")
            details = result.get("data")
            if (
                any(word in message for word in ("验证码", "图片验证", "安全验证", "人机验证", "二次验证"))
                or isinstance(details, dict) and any(details.get(key) for key in ("captcha", "captcha_required"))
            ):
                raise LoginVerificationRequired("科研通要求完成额外的身份验证。")
            raise PermissionError("科研通拒绝了登录，请核对你输入的邮箱和密码。")

        details = result.get("data")
        if not isinstance(details, dict) or not details.get("confirm_token"):
            raise ValueError("科研通未返回登录确认凭据。")
        confirmed = self.json("/site/confirm-login", form={
            "confirm_token": details["confirm_token"],
            field_name: details.get("confirm_csrf") or details.get("csrf") or token["content"],
        }, referer=login_path)
        confirmation = confirmed.get("data")
        if str(confirmed["code"]) != "0" or not isinstance(confirmation, dict) or confirmation.get("confirmed") is not True:
            raise PermissionError("科研通尚未确认本次密码登录。")
        if not self.signed_in():
            raise PermissionError("本次密码登录尚不能访问“我的求助”。")
