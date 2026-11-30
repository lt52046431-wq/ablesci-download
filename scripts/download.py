import argparse
import json
import re
import shutil
import subprocess
import sys
import unicodedata
from http.client import HTTPException
from pathlib import Path
from urllib.parse import unquote, urlsplit

from local_api import LocalApi, save_pdf


def doi_key(value):
    value = re.sub(r"^doi:\s*", "", (value or "").strip(), flags=re.I)
    if re.match(r"^https?://(?:dx\.)?doi\.org/", value, flags=re.I):
        value = unquote(urlsplit(value).path.lstrip("/"))
    return value.casefold()


def title_key(value):
    value = unicodedata.normalize("NFKC", value or "").replace("\xad", "")
    return " ".join(re.findall(r"\w+", value.casefold()))


def load_detail(api, page, request_id):
    detail = api.json(f"/requests/{request_id}?page={page}")
    return {**detail, "page": page}


def candidate_rows(api, args):
    exact_title = title_key(args.title)
    deferred = []
    seen = set()
    for page, row in api.rows():
        request_id = row["request_id"]
        if not request_id or request_id in seen:
            continue
        seen.add(request_id)
        if not exact_title or title_key(row["title"]) == exact_title:
            yield page, request_id
        elif args.doi:
            deferred.append((page, request_id))
    yield from deferred


def matching_records(api, args):
    if args.request_id:
        for page, row in api.rows():
            if row["request_id"] == args.request_id:
                detail = load_detail(api, page, args.request_id)
                if args.doi and doi_key(detail["doi"]) != args.doi:
                    raise ValueError("求助详情中的 DOI 与输入不符。")
                return [detail]
        return []

    records = []
    for page, request_id in candidate_rows(api, args):
        detail = load_detail(api, page, request_id)
        if args.doi and doi_key(detail["doi"]) != args.doi:
            continue
        if args.doi and len(candidate_files(detail)) == 1:
            return [detail]
        records.append(detail)
    return records


def candidate_files(record):
    files = record["files"]
    pdfs = [item for item in files if (item["label"] or "").strip().casefold().endswith(".pdf")]
    return pdfs or files


def choose_file(records):
    for record in records:
        files = candidate_files(record)
        if len(files) == 1:
            return record, files[0]
    return None


def verify_pdf(path, doi, title, *, check_supplement=False):
    if not doi and not title:
        return {"status": "file_only"}
    extractor = shutil.which("pdftotext")
    if extractor:
        command = [extractor, "-f", "1", "-l", "2", "-enc", "UTF-8", str(path), "-"]
    else:
        helper = Path(__file__).with_name("pdf_first_pages.py")
        command = [sys.executable, "-X", "utf8", str(helper), str(path)]
    try:
        extracted = subprocess.run(
            command,
            capture_output=True, encoding="utf-8", errors="replace", timeout=25,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"status": "needs_review", "reason": "PDF 文字提取失败"}
    if extracted.returncode or not extracted.stdout.strip():
        return {"status": "needs_review", "reason": "PDF 首页无法提取可读文字"}
    text = extracted.stdout
    checks = {}
    if doi:
        joined_text = re.sub(r"[ \t]*\r?\n[ \t]*", "", text.casefold())
        resolver = r"(?:(?:https?://)?(?:dx\.)?doi\.org/)?"
        pattern = r"(?<![\w./-])" + resolver + re.escape(doi) + r"(?![\w/-]|\.\w)"
        checks["doi_match"] = bool(re.search(pattern, text.casefold()) or re.search(pattern, joined_text))
    if title:
        checks["title_match"] = (" " + title_key(title) + " ") in (" " + title_key(text) + " ")
    if check_supplement:
        opening = [line.strip() for line in text.splitlines() if line.strip()][:20]
        heading = re.compile(r"^(?:electronic\s+)?(?:supplement(?:ary|al)|supporting)\s+"
                             r"(?:information|materials?|data|appendix|file)\b|^补充(?:材料|信息|文件)", re.I)
        if any(heading.match(line) for line in opening):
            return {"status": "needs_review", "reason": "首页出现补充材料标题", **checks}
    return {"status": "matched" if all(checks.values()) else "needs_review", **checks}


def download(api, args):
    record = None
    attachment_id = args.download_id
    if not attachment_id:
        records = matching_records(api, args)
        if not records:
            return {"result": "not_found"}
        dois = {doi_key(item["doi"]) for item in records}
        if len(records) > 1 and (len(dois) > 1 or "" in dois):
            return {"result": "ambiguous", "records": records}
        selected = choose_file(records)
        if selected is None:
            result = "ambiguous" if any(record["files"] for record in records) else "no_attachment"
            return {"result": result, "records": records}
        record, attachment = selected
        attachment_id = attachment["download_id"]

    target = args.out or Path("outputs", "literature-downloads", f"{attachment_id}.pdf")
    path = save_pdf(api, attachment_id, target)
    doi = args.doi or doi_key(record["doi"] if record else None)
    title = args.title or (record["title"] if record else None)
    return {
        "result": "downloaded",
        "download_id": attachment_id,
        "request_id": record["request_id"] if record else None,
        "request_status": record["status"] if record else None,
        "doi": doi or None,
        "title": title,
        "path": str(path),
        "bytes": path.stat().st_size,
        "verification": verify_pdf(path, doi, title),
    }


def main():
    parser = argparse.ArgumentParser(description="通过本机科研通 API 查询求助并下载 PDF。")
    identifiers = parser.add_mutually_exclusive_group()
    identifiers.add_argument("--request-id", help="科研通求助编号")
    identifiers.add_argument("--download-id", help="科研通附件编号")
    parser.add_argument("--doi", help="DOI 或 doi.org 链接")
    parser.add_argument("--title", help="论文完整题名")
    parser.add_argument("--out", type=Path, help="目标 PDF 路径")
    args = parser.parse_args()
    if args.doi is not None:
        args.doi = doi_key(args.doi)
        if not re.fullmatch(r"10\.\d{4,9}/\S+", args.doi):
            parser.error("DOI 格式有误。")
    for identifier in (args.request_id, args.download_id):
        if identifier is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", identifier):
            parser.error("编号格式有误。")
    if args.title is not None and not title_key(args.title):
        parser.error("请提供有效的完整题名。")
    if not any((args.doi, args.title, args.request_id, args.download_id)):
        parser.error("请提供 DOI、题名、求助编号或附件编号。")
    if args.out and args.out.suffix.casefold() != ".pdf":
        parser.error("输出路径须以 .pdf 结尾。")
    try:
        result = download(LocalApi(), args)
    except (ValueError, OSError, RuntimeError, HTTPException, KeyError) as error:
        print(json.dumps({"result": "error", "message": str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
