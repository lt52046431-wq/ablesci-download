from __future__ import annotations

import hmac
import re
from typing import Literal
from urllib.parse import parse_qs, urljoin, urlparse

from bs4 import BeautifulSoup
from fastapi import Header, HTTPException
from pydantic import BaseModel, Field, model_validator

from .http_session import ORIGIN
from .state import local_api_key


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    if not x_api_key or not hmac.compare_digest(x_api_key.encode(), local_api_key().encode("ascii")):
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key.")


STATUS_LABELS = {
    "求助中": "waiting",
    "待确认": "uploaded",
    "已完结": "finished",
    "已关闭": "closed",
}


class PublishBody(BaseModel):
    mode: Literal["batch", "single"] = "batch"
    doi: str | None = Field(default=None, min_length=3, max_length=500)
    title: str | None = Field(default=None, min_length=3, max_length=500)
    url: str = Field(default="", max_length=2000)
    confirm: bool = False

    @model_validator(mode="after")
    def require_identifier(self) -> PublishBody:
        if not any(value and value.strip() for value in (self.doi, self.title)):
            raise ValueError("Provide a DOI or title.")
        if self.mode == "single":
            if not self.doi or not self.doi.strip():
                raise ValueError("Single-request mode requires a DOI.")
            if not self.title or not self.title.strip():
                raise ValueError("Single-request mode requires a title.")
            if not self.confirm:
                raise ValueError(
                    "Set confirm=true to publish a single literature request."
                )
        return self

    @property
    def query_text(self) -> str:
        return (self.doi or "").strip() or (self.title or "").strip()


class AcceptBody(BaseModel):
    confirm: Literal[True]


def clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def safe_filename(value: str, fallback: str) -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    return value or fallback


def parse_request_rows(html: str) -> list[dict[str, object]]:
    soup = BeautifulSoup(html, "html.parser")
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        header_index = None
        column_indexes: dict[str, int] = {}

        for index, row in enumerate(rows):
            headers = row.find_all(["th", "td"], recursive=False)
            names = [clean_text(cell.get_text(" ", strip=True)) for cell in headers]
            normalized = {
                "created_at": next(
                    (i for i, name in enumerate(names) if "时间" in name), None
                ),
                "title": next(
                    (i for i, name in enumerate(names) if "标题" in name), None
                ),
                "status": next(
                    (i for i, name in enumerate(names) if "状态" in name), None
                ),
            }
            if all(value is not None for value in normalized.values()):
                header_index = index
                column_indexes = {
                    key: int(value) for key, value in normalized.items()
                }
                break

        if header_index is None:
            continue

        results: list[dict[str, object]] = []
        for row in rows[header_index + 1 :]:
            cells = row.find_all("td", recursive=False)
            if not cells or max(column_indexes.values()) >= len(cells):
                continue

            time_cell = cells[column_indexes["created_at"]]
            title_cell = cells[column_indexes["title"]]
            status_cell = cells[column_indexes["status"]]
            created_at = clean_text(time_cell.get_text(" ", strip=True))
            status_label = clean_text(status_cell.get_text(" ", strip=True))
            if not created_at or not status_label:
                continue

            title_link = None
            detail_id = None
            download_id = None
            for link in row.select("a[href]"):
                target = urlparse(urljoin(ORIGIN, link.get("href", "")))
                if target.path.rstrip("/") == "/assist/download":
                    download_id = parse_qs(target.query).get("id", [None])[0]
                elif target.path.rstrip("/") == "/assist/detail" and not detail_id:
                    detail_id = parse_qs(target.query).get("id", [None])[0]
                    title_link = link
                elif title_link is None and clean_text(
                    link.get_text(" ", strip=True)
                ):
                    title_link = link

            title = (
                clean_text(title_link.get_text(" ", strip=True))
                if title_link
                else clean_text(title_cell.get_text(" ", strip=True))
            )
            checkbox = row.select_one(
                'input[name="assistID"]:not([disabled]), input[name="id[]"]:not([disabled])'
            )
            accept_id = checkbox.get("value") if checkbox else None
            row_id = accept_id or download_id or detail_id

            results.append(
                {
                    "id": str(row_id) if row_id else None,
                    "request_id": detail_id,
                    "accept_id": str(accept_id) if accept_id else None,
                    "download_id": str(download_id) if download_id else None,
                    "created_at": created_at,
                    "title": title,
                    "status": STATUS_LABELS.get(status_label, "unknown"),
                    "status_label": status_label,
                    "can_accept": bool(accept_id and status_label == "待确认"),
                    "can_download": bool(download_id),
                }
            )
        return results

    raise ValueError("Could not find the request table in the platform page.")
