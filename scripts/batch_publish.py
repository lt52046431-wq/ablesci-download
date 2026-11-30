import argparse
import json
import re
import sys
from http.client import HTTPException

from download import doi_key, load_detail
from local_api import LocalApi


def batch_publish(api, dois, point, max_total_point, confirm=False):
    items = {doi: {"doi": doi, "status": "planned"} for doi in dois}
    status = api.json("/requests/publish-batch/status")
    report = {"mode": "submit" if confirm else "preview", "account": status, "items": list(items.values())}
    if not status["available"]:
        for item in items.values():
            item["status"] = "account_unavailable"
        return report
    remaining = set(items)
    for page, row in api.rows():
        if not row["request_id"]:
            continue
        detail = load_detail(api, page, row["request_id"])
        doi = doi_key(detail["doi"])
        if doi in remaining:
            items[doi].update(status="exists", request_id=detail["request_id"])
            remaining.remove(doi)
            if not remaining:
                break
    cost = len(remaining) * point
    report["planned_points"] = cost
    if cost > max_total_point:
        report["message"] = f"清单预计 {cost} 积分，超过整批预算 {max_total_point}。"
        for doi in remaining:
            items[doi]["status"] = "over_budget"
    elif confirm and remaining:
        body = {"dois": [doi for doi in items if doi in remaining], "point": point,
                "max_total_point": max_total_point, "confirm": True}
        try:
            response = api.json("/requests/publish-batch", body)
        except (OSError, RuntimeError, ValueError, HTTPException) as error:
            report["message"] = f"请按 DOI 回查清单后继续。{error}"
            for doi in remaining:
                items[doi]["status"] = "check_required"
        else:
            for result in response["items"]:
                items[result["doi"]].update(result)
    return report


def main():
    parser = argparse.ArgumentParser(description="查重并通过科研通批量发布页提交 DOI 清单。")
    parser.add_argument("--doi", nargs="+", required=True)
    parser.add_argument("--point", type=int, required=True, help="每篇悬赏积分")
    parser.add_argument("--max-total-point", type=int, required=True, help="整批积分上限")
    parser.add_argument("--confirm", action="store_true", help="提交可发布的条目")
    args = parser.parse_args()
    dois = [doi_key(raw) for raw in args.doi]
    if any(not re.fullmatch(r"10\.\d{4,9}/\S+", doi) for doi in dois):
        parser.error("请提供有效的 DOI 清单。")
    if min(args.point, args.max_total_point) < 0:
        parser.error("积分应为非负整数。")
    try:
        report = batch_publish(LocalApi(), dois, args.point, args.max_total_point, confirm=args.confirm)
    except (OSError, ValueError, RuntimeError, HTTPException, KeyError) as error:
        print(json.dumps({"result": "error", "message": str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return int(any(item["status"] in {"check_required", "unconfirmed"} for item in report["items"]))


if __name__ == "__main__":
    sys.exit(main())
