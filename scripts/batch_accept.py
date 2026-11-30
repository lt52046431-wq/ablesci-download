import argparse
import json
import re
import sys
from http.client import HTTPException
from pathlib import Path

from download import doi_key, load_detail, verify_pdf
from local_api import ApiError, LocalApi, save_pdf


def locate(api, status, request_ids=None):
    matches = {}
    for page, row in api.rows(status):
        request_id = row["request_id"]
        if request_id and (request_ids is None or request_id in request_ids):
            matches[request_id] = (page, row)
            if request_ids is not None and len(matches) == len(request_ids):
                break
    return matches


def verify_attachment(api, item, all_page, directory):
    detail = load_detail(api, all_page, item["request_id"])
    download_id = item["download_id"]
    attachment = next((entry for entry in detail["files"] if entry["download_id"] == download_id), None)
    if detail["status"] != "uploaded" or not attachment or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", download_id):
        item["status"] = "changed"
        return
    label = attachment.get("label") or ""
    if re.search(r"supplement(?:ary|al)|supporting[\s_-]+info|(?:^|[_.\s-])(?:e?si)(?=[_.\s-]|$)|补充", label, re.I):
        item.update(status="needs_review", message="待采纳附件标为补充材料。")
        return
    try:
        path = save_pdf(api, download_id, directory / f"{download_id}.pdf")
    except (ValueError, FileExistsError) as error:
        item.update(status="needs_review", message=str(error))
        return
    verification = verify_pdf(path, doi_key(detail["doi"]), detail["title"], check_supplement=True)
    item.update(path=str(path), verification=verification,
                status="verified" if verification["status"] == "matched" else "needs_review")


def submit_verified(api, verified):
    body = [{"request_id": item["request_id"], "download_id": item["download_id"], "page": item["page"]}
            for item in verified]
    message = None
    try:
        api.json("/requests/accept-batch", {"confirm": True, "items": body})
    except (ApiError, OSError, HTTPException, ValueError) as error:
        message = str(error)
    for item in verified:
        item["status"] = "unconfirmed" if message else "accept_sent"
    try:
        finished = locate(api, "finished", {item["request_id"] for item in verified})
    except (ApiError, OSError, HTTPException, ValueError) as error:
        return f"{message + ' · ' if message else ''}回查已完结列表失败，{error}"
    for item in verified:
        if item["request_id"] in finished:
            item["status"] = "finished"
    return message


def batch_accept(api, request_ids, directory, verify=False, confirm=False):
    pending = locate(api, "uploaded", request_ids)
    results = {}
    for request_id, (page, row) in pending.items():
        results[request_id] = {
            "request_id": request_id, "download_id": row["download_id"], "title": row["title"], "page": page,
            "status": "pending" if row["can_accept"] and row["download_id"] else "changed",
        }
    missing = set(request_ids or []) - pending.keys()
    if missing:
        finished = locate(api, "finished", missing)
        for request_id in sorted(missing):
            results[request_id] = {"request_id": request_id, "status": "already_finished"
                                   if request_id in finished else "not_pending"}
    report = {"mode": "submit" if confirm else ("verify" if verify else "preview"), "items": list(results.values())}
    if not (confirm or verify):
        return report
    candidates = {key for key, item in results.items() if item["status"] == "pending"}
    if not candidates:
        return report
    all_rows = locate(api, "all", candidates)
    for request_id, item in results.items():
        if request_id not in candidates:
            continue
        if request_id not in all_rows:
            item["status"] = "changed"
            continue
        try:
            verify_attachment(api, item, all_rows[request_id][0], directory)
        except ApiError as error:
            if error.status in (401, 403, 429):
                raise
            item.update(status="needs_review", message=str(error))
    verified = [item for item in results.values() if item["status"] == "verified"]
    if confirm and verified:
        message = submit_verified(api, verified)
        if message:
            report["message"] = message
    return report


def main():
    parser = argparse.ArgumentParser(description="预览、核对或批量采纳科研通待确认附件。")
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--request-id", nargs="+", help="本次选择的求助编号")
    scope.add_argument("--all-uploaded", action="store_true", help="选择当前账号全部待确认求助")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--verify", action="store_true", help="下载并核对 PDF")
    action.add_argument("--confirm", action="store_true", help="下载核对后提交采纳并查询结果")
    parser.add_argument("--out-dir", type=Path, default=Path("outputs/literature-downloads"))
    args = parser.parse_args()
    if any(not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value) for value in args.request_id or []):
        parser.error("求助编号格式有误。")
    try:
        report = batch_accept(LocalApi(), set(args.request_id) if args.request_id else None, args.out_dir,
                              args.verify, args.confirm)
    except (ApiError, OSError, ValueError, HTTPException, RuntimeError, KeyError) as error:
        print(json.dumps({"result": "error", "message": str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return int(any(item["status"] in {"accept_sent", "unconfirmed"} for item in report["items"]))


if __name__ == "__main__":
    sys.exit(main())
