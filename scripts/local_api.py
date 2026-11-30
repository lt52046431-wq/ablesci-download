import filecmp
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from service.state import PORT, TITLE, local_api_key


ORIGIN = f"http://127.0.0.1:{PORT}"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ApiError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(f"HTTP {status} · {message}")
        self.status = status


class LocalApi:
    def __init__(self):
        self.key = local_api_key()
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.ensure_service()

    def ready(self):
        try:
            with self.opener.open(ORIGIN + "/openapi.json", timeout=4) as response:
                schema = json.load(response)
        except URLError as error:
            if isinstance(error.reason, ConnectionRefusedError):
                return False
            raise
        required = {"/requests/{request_id}": "get", "/requests/accept-batch": "post",
                    "/requests/publish-batch": "post", "/requests/publish-batch/status": "get"}
        if (schema.get("info", {}).get("title") != TITLE
                or any(method not in schema.get("paths", {}).get(path, {}) for path, method in required.items())):
            raise RuntimeError(f"端口 {PORT} 上的服务与本技能不匹配。请检查该端口的占用情况。")
        return True

    def ensure_service(self):
        if self.ready():
            return
        with open(os.devnull, "wb") as quiet:
            process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "service.http_api:app", "--host", "127.0.0.1",
                 "--port", str(PORT), "--no-access-log"],
                cwd=Path(__file__).resolve().parent,
                stdin=subprocess.DEVNULL, stdout=quiet, stderr=quiet,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if self.ready():
                return
            if process.poll() is not None:
                break
            time.sleep(0.3)
        raise RuntimeError("本机服务启动失败。请核对运行依赖与端口，参见 SKILL.md 的首次使用说明。")

    def open(self, path, body=None, *, timeout=150):
        headers = {"X-API-Key": self.key}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        request = Request(ORIGIN + path, headers=headers, data=data)
        try:
            return self.opener.open(request, timeout=timeout)
        except HTTPError as error:
            with error:
                try:
                    detail = json.load(error).get("detail")
                except (ValueError, AttributeError):
                    detail = None
            message = detail if isinstance(detail, str) else "本机接口未能完成请求。"
            raise ApiError(error.code, message) from error

    def json(self, path, body=None):
        timeout = 150
        if body and path == "/requests/publish-batch":
            timeout += 50 * len(body.get("dois", []))
        elif body and path == "/requests/accept-batch":
            timeout += 50 * len({item.get("page", 1) for item in body.get("items", [])})
        try:
            response = self.open(path, body, timeout=timeout)
        except ApiError as error:
            if body is not None or error.status not in (502, 504):
                raise
            time.sleep(2)
            response = self.open(path)
        with response:
            return json.load(response)

    def rows(self, status="all"):
        for page in range(1, 101):
            try:
                items = self.json(f"/requests?status={status}&page={page}")["items"]
            except ApiError as error:
                if page > 1 and error.status == 404:
                    return
                raise
            if not items:
                return
            for row in items:
                yield page, row
        raise RuntimeError("已到接口的第 100 页，查询范围仍可能不完整。可用附件编号直接下载。")


def save_pdf(api, download_id, target):
    target = target.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    with api.open(f"/downloads/{download_id}") as response:
        with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".part", delete=False) as stream:
            temporary = Path(stream.name)
        try:
            with temporary.open("wb") as stream:
                signature = response.read(5)
                if signature != b"%PDF-":
                    raise ValueError("附件不是可识别的 PDF。请核对附件编号或选择正文附件。")
                stream.write(signature)
                shutil.copyfileobj(response, stream)
            size = temporary.stat().st_size
            length = response.headers.get("Content-Length")
            with temporary.open("rb") as stream:
                stream.seek(max(0, size - 1024))
                complete = b"%%EOF" in stream.read()
            if not complete or (length is not None and int(length) != size):
                raise ValueError("PDF 传输不完整。")
            try:
                if os.name == "nt":
                    temporary.rename(target)
                else:
                    os.link(temporary, target)
            except FileExistsError:
                if not filecmp.cmp(temporary, target, shallow=False):
                    raise FileExistsError(f"目标已存在且内容不同，请指定另一个 --out 路径。{target}") from None
            return target
        finally:
            temporary.unlink(missing_ok=True)
