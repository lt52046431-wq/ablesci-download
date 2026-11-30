import json
import re
import secrets
import shutil
import tempfile
import threading
import time
from http.client import HTTPException as HTTPTransportError
from pathlib import Path
from typing import Annotated, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .api_support import AcceptBody, PublishBody, parse_request_rows, require_api_key, safe_filename
from .http_session import HttpSession, LoginVerificationRequired, ORIGIN, SESSION_FILE
from .state import STATE_DIR, TITLE


app = FastAPI(title=TITLE, dependencies=[Depends(require_api_key)])
DOWNLOAD_DIR = STATE_DIR / "downloads"
account_lock = threading.Lock()


class SingleRequest(PublishBody):
    mode: Literal["single"] = "single"
    max_point: int | None = Field(default=None, ge=0)


class AcceptFile(AcceptBody):
    download_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")


class AcceptanceItem(BaseModel):
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    download_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    page: int = Field(default=1, ge=1, le=100)


class BatchAcceptance(AcceptBody):
    items: list[AcceptanceItem] = Field(min_length=1)


class BatchPublication(AcceptBody):
    dois: list[Annotated[str, Field(pattern=r"^10\.[0-9]{4,9}/\S+$", max_length=500)]] = Field(min_length=1)
    point: int = Field(ge=0)
    max_total_point: int = Field(ge=0)


def session_for_call():
    with account_lock:
        session = HttpSession()
        try:
            if not session.cookies or not session.signed_in():
                raise HTTPException(401, "请先在本机终端运行 scripts/login.py 登录科研通。")
            try:
                yield session
            finally:
                session.save()
        except LoginVerificationRequired as error:
            raise HTTPException(403, str(error)) from error
        except PermissionError as error:
            raise HTTPException(401, str(error)) from error
        except HTTPError as error:
            status = error.code if error.code in (401, 403, 429) else 502
            raise HTTPException(status, f"科研通返回 HTTP {error.code}。") from error
        except (URLError, TimeoutError) as error:
            raise HTTPException(502, "科研通未能完成请求。涉及发布或采纳时，请先查询求助状态。") from error
        except ValueError as error:
            raise HTTPException(502, "未能识别科研通的应答。请先查询记录状态。") from error


def csrf_value(page):
    field = page.select_one('meta[name="csrf-token"]')
    token = field.get("content") if field else None
    if not token:
        field = page.select_one('input[name="_csrf"]')
        token = field.get("value") if field else None
    if not token:
        raise HTTPException(502, "页面缺少表单验证字段。")
    return token


def checked_post(session, path, form, referer):
    payload = session.json(path, form=form, referer=referer)
    if str(payload["code"]) != "0":
        message = BeautifulSoup(str(payload.get("msg") or "科研通拒绝了请求。"), "html.parser")
        raise HTTPException(409, message.get_text(" ", strip=True)[:300])
    return payload


@app.post("/session/open")
def open_session(session: HttpSession = Depends(session_for_call)):
    return {"authenticated": True, "transport": "http", "login_method": "password"}


@app.get("/session/status")
def session_status():
    with account_lock:
        session = HttpSession()
        authenticated = SESSION_FILE.is_file() and session.signed_in()
        if authenticated:
            session.save()
        return {"authenticated": authenticated, "transport": "http", "login_method": "password"}


def account_rows(session, status, page):
    params = {} if status == "all" else {"status": status}
    params["page"] = str(page)
    document = session.page("/my/assist-my?" + urlencode(params))
    current = document.select_one(".pagination .active")
    if page > 1 and (not current or current.get_text(strip=True) != str(page)):
        raise HTTPException(404, "该页不存在。")
    try:
        return parse_request_rows(str(document))
    except ValueError as error:
        raise HTTPException(502, "未能识别科研通求助列表。") from error


@app.get("/requests")
def list_requests(
    status: Literal["all", "waiting", "uploaded", "finished", "closed"] = "all",
    page: int = Query(default=1, ge=1, le=100),
    session: HttpSession = Depends(session_for_call),
):
    return {"page": page, "status": status, "items": account_rows(session, status, page)}


def create_form(document):
    field = document.select_one('input[name="Assist[doi]"]')
    form = field.find_parent("form") if field else None
    if not form:
        raise HTTPException(502, "未能找到单篇求助表单。")
    values = {}
    for control in form.select("input[name]:not([disabled]), textarea[name]:not([disabled])"):
        if control.get("type") in ("checkbox", "radio") and not control.has_attr("checked"):
            continue
        values[control["name"]] = (
            control.get_text() if control.name == "textarea" else control.get("value", "")
        )
    if not values.get("Assist[close_at]"):
        scripts = "\n".join(script.string or "" for script in document.find_all("script"))
        deadline = re.search(
            r"""['"]#Assist-close_at['"]\s*\)\s*\.val\(\s*['"](\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})['"]""",
            scripts,
        )
        if deadline:
            values["Assist[close_at]"] = deadline[1]
    if not all(values.get(name) for name in ("Assist[type]", "Assist[suppl]", "Assist[close_at]")):
        raise HTTPException(502, "单篇求助表单缺少默认值。")
    values["_csrf"] = csrf_value(document)
    return values


@app.post("/requests")
def publish(body: SingleRequest, session: HttpSession = Depends(session_for_call)):
    entry = "/assist/create"
    values = create_form(session.page(entry))
    doi, title, url = body.doi.strip(), body.title.strip(), body.url.strip()
    lookup = {"doi": doi, "url": url, "_csrf": values["_csrf"]}
    quote_result = checked_post(session, "/assist/query-lowest-point", lookup, entry)
    try:
        point = int(quote_result["point"])
    except (KeyError, ValueError, TypeError) as error:
        raise HTTPException(502, "科研通未返回有效报价。") from error
    if point < 0:
        raise HTTPException(502, "科研通报价无效。")
    if body.max_point is not None and point > body.max_point:
        raise HTTPException(409, f"科研通报价 {point} 积分，超过指定上限 {body.max_point}。")
    checked_post(session, "/assist/check-before-assist-create", {**lookup, "title": title, "point": str(point)}, entry)
    values.update({"Assist[doi]": doi, "Assist[title]": title, "Assist[url]": url, "Assist[point]": str(point)})
    result = checked_post(session, entry, values, entry)
    detail = urlsplit(urljoin(ORIGIN, (result.get("data") or {}).get("url", "")))
    request_id = None
    if detail.netloc == urlsplit(ORIGIN).netloc and detail.path == "/assist/detail":
        request_id = parse_qs(detail.query).get("id", [None])[0]
    return {"result": "published", "request_id": request_id, "point": point, "platform_code": result["code"]}


BATCH_PAGE = "/assist/create-batch"


def batch_form(session):
    document = session.page(BATCH_PAGE)
    notices = [line for line in document.stripped_strings if "才可发起" in line or "您当前剩余" in line]
    if notices or (document.title and "积分不够" in document.title.get_text()):
        return None, " ".join(notices) or "积分不够。"
    queue_script = any("ajaxCreateBatch" in (script.string or "") for script in document.find_all("script"))
    if not document.select_one('[name="doi"]') and not queue_script:
        raise HTTPException(502, "当前页无法识别为科研通批量发布表单。")
    return csrf_value(document), None


@app.get("/requests/publish-batch/status")
def batch_publish_status(session: HttpSession = Depends(session_for_call)):
    token, message = batch_form(session)
    return {"available": token is not None, "message": message}


@app.post("/requests/publish-batch")
def publish_batch(body: BatchPublication, session: HttpSession = Depends(session_for_call)):
    dois = list(dict.fromkeys(doi.casefold() for doi in body.dois))
    if body.point * len(dois) > body.max_total_point:
        raise HTTPException(409, f"共 {len(dois)} 篇，每篇 {body.point} 积分，超过整批授权预算。")
    token, message = batch_form(session)
    if not token:
        raise HTTPException(403, message)
    items = [{"doi": doi, "status": "not_sent"} for doi in dois]
    for index, item in enumerate(items):
        if index:
            time.sleep(1)
        timestamp = time.time_ns() // 1_000_000
        form = {"doi": item["doi"], "point": str(body.point), "_csrf": token,
                "r": f"{timestamp}.{secrets.randbelow(10_000):04d}"}
        path = f"{BATCH_PAGE}?r={timestamp}0.{secrets.randbits(54)}"
        try:
            result = session.json(path, form=form, referer=BATCH_PAGE)
        except (OSError, ValueError, HTTPTransportError) as error:
            item.update(status="unconfirmed", message="请按 DOI 回查求助记录。", error=type(error).__name__)
            break
        item["platform_code"] = result["code"]
        if str(result["code"]) != "0":
            item.update(status="check_required",
                        message=BeautifulSoup(str(result.get("msg", "")), "html.parser").get_text(" ", strip=True)[:300])
            break
        item["status"] = "sent_to_platform"
        data = result.get("data")
        if isinstance(data, dict) and isinstance(data.get("url"), str):
            location = urlsplit(urljoin(ORIGIN, data["url"]))
            if location.netloc == urlsplit(ORIGIN).netloc and location.path == "/assist/detail":
                item["request_id"] = parse_qs(location.query).get("id", [None])[0]
    return {"point_per_paper": body.point, "items": items}


def check_identifier(identifier):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", identifier):
        raise HTTPException(422, "编号格式有误。")


@app.get("/requests/{request_id}")
def request_detail(
    request_id: str, page: int = Query(default=1, ge=1, le=100),
    session: HttpSession = Depends(session_for_call),
):
    check_identifier(request_id)
    row = next(
        (item for item in account_rows(session, "all", page) if item["request_id"] == request_id),
        None,
    )
    if row is None:
        raise HTTPException(404, "当前账号的这一页没有该求助。")
    document = session.page("/assist/detail?" + urlencode({"id": request_id}))
    doi_field = document.select_one(".assist-doi")
    doi = re.search(r"\b10\.\d{4,9}/\S+", doi_field.get_text(" ", strip=True)) if doi_field else None
    files = {}
    if row["download_id"]:
        files[row["download_id"]] = None
    for link in document.select('a[href*="/assist/download"]'):
        target = urlsplit(urljoin(ORIGIN, link["href"]))
        if target.scheme != "https" or target.netloc != urlsplit(ORIGIN).netloc or target.path != "/assist/download":
            continue
        download_id = parse_qs(target.query).get("id", [""])[0]
        if re.fullmatch(r"[A-Za-z0-9_-]{1,100}", download_id):
            label = link.get_text(" ", strip=True)
            if download_id not in files or not files[download_id] or link.find_parent(class_="file-info"):
                files[download_id] = label
    return {
        "request_id": request_id, "status": row["status"], "title": row["title"],
        "doi": doi[0] if doi else None,
        "files": [{"download_id": key, "label": value} for key, value in files.items()],
    }


@app.get("/downloads/{download_id}")
def download(download_id: str, session: HttpSession = Depends(session_for_call)):
    check_identifier(download_id)
    source = "/assist/download?id=" + quote(download_id)
    page = session.page(source)
    config = None
    for script in page.find_all("script"):
        match = re.search(r"\bconst\s+config\s*=\s*(?=\{)", script.string or "")
        if match:
            try:
                candidate, _ = json.JSONDecoder().raw_decode(script.string[match.end():])
            except ValueError:
                continue
            if candidate.get("hashid") == download_id and candidate.get("tokenUrl") == "/file/request-download-token":
                config = candidate
                break
    if not config:
        raise HTTPException(502, "未找到此附件的下载配置。")
    channel = config["defaultChannel"]
    if channel not in ("normal", "highspeed"):
        raise HTTPException(502, "未能识别科研通下载线路。")
    form = {
        "type": "assistFile", "id": download_id, "channel": channel,
        "highspeed": "0" if channel == "normal" else "1", "fallback": "0",
        "file_server": str(config["defaultServerId"]) if channel == "normal" else "0",
        "remove_sensitive": "1", "_csrf": csrf_value(page),
    }
    grant = checked_post(session, config["tokenUrl"], form, source)["data"]
    endpoint = urlsplit(urljoin(ORIGIN, grant.get("host") or ""))
    same_site = endpoint.netloc == urlsplit(ORIGIN).netloc and grant.get("transport") == "cdn"
    file_node = (
        grant.get("transport") in ("normal", "vip")
        and endpoint.netloc in config.get("allowedNodeHosts", [])
        and endpoint.netloc.endswith(".ablesci.com")
    )
    if (
        endpoint.scheme != "https" or not (same_site or file_node)
        or endpoint.path != "/file/download" or grant.get("channel") != channel
        or not grant.get("token")
    ):
        raise HTTPException(502, "科研通返回的文件线路与页面不匹配。")
    query = parse_qs(endpoint.query, keep_blank_values=True)
    query["token"] = [grant["token"]]
    token_url = endpoint._replace(query=urlencode(query, doseq=True), fragment="").geturl()
    directory = DOWNLOAD_DIR / "http"
    directory.mkdir(parents=True, exist_ok=True)
    filename = safe_filename(grant.get("output_filename") or "", f"{download_id}.pdf")
    target = directory / f"{download_id}-{filename}"
    temporary = None
    try:
        request = Request(token_url, headers={"Referer": ORIGIN + source})
        open_file = session.opener.open if same_site else urlopen
        with open_file(request, timeout=90) as response:
            if response.headers.get_content_type() in ("text/html", "application/json"):
                raise HTTPException(502, "文件线路返回了提示信息。")
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as output:
                temporary = Path(output.name)
                shutil.copyfileobj(response, output)
            expected = response.headers.get("Content-Length")
            size = temporary.stat().st_size
            if size == 0 or (expected and size != int(expected)):
                raise HTTPException(502, "附件传输不完整。")
        temporary.replace(target)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)
    return FileResponse(target, filename=filename)


def send_acceptance(session, items):
    if len({item.request_id for item in items}) != len(items):
        raise HTTPException(422, "清单含有重复的求助编号。")
    by_page = {}
    for item in items:
        by_page.setdefault(item.page, []).append(item)
    selected = {}
    for page, page_items in by_page.items():
        source = f"/my/assist-my?status=uploaded&page={page}"
        document = session.page(source)
        rows = parse_request_rows(str(document))
        for item in page_items:
            matches = [row for row in rows if row["request_id"] == item.request_id]
            if len(matches) != 1 or not matches[0]["can_accept"] or matches[0]["download_id"] != item.download_id:
                raise HTTPException(409, f"请刷新待确认记录并核对 {item.request_id} 的附件。")
            selected[item.request_id] = matches[0]["accept_id"]
        token = csrf_value(document)
    if len(set(selected.values())) != len(items):
        raise HTTPException(409, "多条求助指向了相同的应助记录，请重新核对。")
    form = [("id[]", selected[item.request_id]) for item in items]
    form.append(("_csrf", token))
    result = checked_post(session, "/my/assist-accept-batch", form, source)
    return result["code"]


@app.post("/requests/accept-batch")
def accept_batch(body: BatchAcceptance, session: HttpSession = Depends(session_for_call)):
    code = send_acceptance(session, body.items)
    return {"result": "accept_sent", "request_ids": [item.request_id for item in body.items], "platform_code": code}


@app.post("/requests/{request_id}/accept")
def accept(
    request_id: str, body: AcceptFile, page: int = Query(default=1, ge=1, le=100),
    session: HttpSession = Depends(session_for_call),
):
    check_identifier(request_id)
    item = AcceptanceItem(request_id=request_id, download_id=body.download_id, page=page)
    code = send_acceptance(session, [item])
    return {"result": "accept_sent", "request_id": request_id, "platform_code": code}
