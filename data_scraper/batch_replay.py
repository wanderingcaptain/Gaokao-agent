"""批量核查本地夸克专业分数线快照。院校按快照文件名匹配，省份、科类、年份按响应核对。"""
import argparse
import json
from pathlib import Path

from scraper import OUTPUT_DIR, parse_luqu_response


def check_task(directory, school, province, year, subject):
    task = dict(school=school, province=province, year=year, subject=subject)
    result = dict(task=task, files=[], matched_files=0, distinct_source_rows=0)
    unique_rows = set()
    for path in sorted(directory.glob("*_zhuanyefenshuxian.json")):
        if path.name.partition("_")[0] != school:
            continue
        evidence = {"file": path.name}
        result["files"].append(evidence)
        try:
            entry = json.loads(path.read_text(encoding="utf-8-sig"))
            body = entry["body"]
            data = body["data"]
            actual = [data.get(key) for key in ("cur_province", "cur_year", "cur_genre")]
            evidence["returned_filters"] = actual
            if [str(v) for v in actual] != [province, year, subject]:
                evidence["status"] = "筛选不符"
                continue
            if entry["position"] != "zhuanyefenshuxian" or str(body["status"]) != "0":
                raise ValueError("栏目或响应状态异常")
            rows = json.loads(data["major_scorelines"])["data"]["dataSource"]
            parsed = parse_luqu_response(body, school, province, year, "", subject)
            if not rows or len(parsed) != len(rows) or any(r["min_score"] is None for r in parsed):
                raise ValueError("明细为空或部分行无法确认年份、专业及分数")
            unique_rows.update(json.dumps(row, ensure_ascii=False, sort_keys=True) for row in rows)
            result["matched_files"] += 1
            evidence["status"] = "匹配"
        except (OSError, KeyError, TypeError, AttributeError, ValueError) as exc:
            evidence["status"] = f"无效快照：{exc}"
    result["distinct_source_rows"] = len(unique_rows)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=OUTPUT_DIR)
    parser.add_argument("--schools", nargs="+", required=True)
    parser.add_argument("--years", nargs="+", required=True)
    parser.add_argument("--province", required=True)
    parser.add_argument("--subject", default="首选物理")
    args = parser.parse_args()
    if not args.input.is_dir():
        parser.error(f"找不到快照目录 {args.input}")
    results = [check_task(args.input, school, args.province, year, args.subject)
               for school in args.schools for year in args.years]
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0 if all(r["matched_files"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
