"""开课复习的间隔重复：读写 学员/进度.md 里「复习」一节的表。

间隔按遗忘曲线固定：答对升一级，下次 = 今天 + 1 / 3 / 7 / 14 天（升到级 1–4）；
级 4 再答对就毕业（级写 ✓）。答错回到级 0，下次 = 明天。模糊（想了很久、拿不准）级不变，下次 = 明天。

用法：
    python 工具/复习.py due   [--date 2026-12-20] [--n 3] [--max N]  # 出今天的题
    python 工具/复习.py grade --date 2026-12-20 3=ok 7=no 12=fuzzy   # 记录评分
    python 工具/复习.py stats [--date 2026-12-20]                    # 各级条数与未来 7 天到期统计
    python 工具/复习.py check                                        # 规则 8：核验答案是否出自 作文集.md
打卡里自己用对了一条，也用 grade 记 ok；写错了记 no。
"""
import argparse
import datetime as dt
import os
import re
import sys
import tempfile

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_STUDENT_DIR = os.path.abspath(os.path.join(SCRIPT_DIR, "..", "学员"))
PATH = os.path.join(DEFAULT_STUDENT_DIR, "进度.md")
ESSAYS = os.path.join(DEFAULT_STUDENT_DIR, "作文集.md")

HEADER = "| # | 中文 | 答案 | 考点 | 级 | 下次 | 记录 |"
HEADER_CELLS = ["#", "中文", "答案", "考点", "级", "下次", "记录"]
GAPS = {1: 1, 2: 3, 3: 7, 4: 14}
VALID_LEVELS = {"0", "1", "2", "3", "4", "✓"}

ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LEGACY_DATE_RE = re.compile(r"^\d{2}-\d{2}$")
LEGACY_LOG_RE = re.compile(r"(?<!\d-)(?<!\d)\d{2}-\d{2}(?!\d)")


class ReviewError(Exception):
    """可预期、可友好提示的输入或数据错误。"""


def _reconfigure_utf8():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def resolve_paths(student_dir=None, progress_path=None, essays_path=None):
    base_dir = os.path.abspath(student_dir) if student_dir else DEFAULT_STUDENT_DIR
    p_path = os.path.abspath(progress_path) if progress_path else os.path.join(base_dir, "进度.md")
    e_path = os.path.abspath(essays_path) if essays_path else os.path.join(base_dir, "作文集.md")
    return p_path, e_path


def parse_date(s):
    s = s.strip()
    if LEGACY_DATE_RE.match(s):
        raise ValueError(f"旧格式日期「{s}」缺少四位年份（需为 YYYY-MM-DD）")
    if not ISO_DATE_RE.match(s):
        raise ValueError(f"日期格式错误「{s}」（应为 YYYY-MM-DD，例如 2026-12-20）")
    y, m, d = (int(x) for x in s.split("-"))
    try:
        return dt.date(y, m, d)
    except ValueError as e:
        raise ValueError(f"无效日期「{s}」：{e}")


def fmt(d):
    return d.strftime("%Y-%m-%d")


def _split_cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _is_separator_row(line):
    s = line.strip()
    return s.startswith("|") and "-" in s and bool(re.fullmatch(r"[\|\s:-]+", s))


def _validate_rows(rows, progress_path):
    legacy_issues = []
    for r in rows:
        row_issues = []
        if LEGACY_DATE_RE.match(r["next"]):
            row_issues.append(f"下次={r['next']}")
        legacy_tokens = LEGACY_LOG_RE.findall(r["log"])
        if legacy_tokens:
            row_issues.append(f"记录={' '.join(legacy_tokens)}")
        if row_issues:
            legacy_issues.append((r["no"], r["line"] + 1, "，".join(row_issues)))

    if legacy_issues:
        details = "\n".join(
            f"  - 第 {line_no} 行（#{no}）：{desc}" for no, line_no, desc in legacy_issues
        )
        raise ReviewError(
            "检测到旧格式 MM-DD 日期（本工具已统一使用 YYYY-MM-DD，不再猜测年份，未改动进度文件）：\n"
            f"{details}\n"
            f"迁移方法：请打开 {progress_path}，对照实际学习年份将上述 MM-DD 手动补全为 YYYY-MM-DD"
            "（例如将 10-12 改为 2026-10-12），保存后再重新运行命令。"
        )

    for r in rows:
        nxt = r["next"]
        needs_date = ("停出" not in r["log"]) and (r["lvl"] != "✓") and bool(r["log"])
        if needs_date:
            try:
                parse_date(nxt)
            except ValueError as e:
                raise ReviewError(
                    f"进度表第 {r['line'] + 1} 行（#{r['no']}）的「下次」日期无效：{e}"
                )
        elif nxt not in ("", "—", "-"):
            try:
                parse_date(nxt)
            except ValueError as e:
                raise ReviewError(
                    f"进度表第 {r['line'] + 1} 行（#{r['no']}）的「下次」日期无效：{e}"
                )


def load(progress_path):
    if not os.path.isfile(progress_path):
        return None, "\n", [], False
    try:
        with open(progress_path, encoding="utf-8", newline="") as f:
            raw = f.read()
    except UnicodeDecodeError:
        raise ReviewError(f"无法以 UTF-8 解码进度文件：{progress_path}")
    except OSError as e:
        raise ReviewError(f"无法读取进度文件 {progress_path}：{e}")

    nl = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.replace("\r\n", "\n").split("\n")

    start = None
    for idx, line in enumerate(lines):
        s = line.strip()
        if s.startswith("|") and _split_cells(s) == HEADER_CELLS:
            start = idx
            break

    if start is None:
        return lines, nl, [], False

    rows = []
    seen_nos = set()
    i = start + 1
    if i < len(lines) and _is_separator_row(lines[i]):
        i += 1

    while i < len(lines) and lines[i].strip().startswith("|"):
        if _is_separator_row(lines[i]):
            i += 1
            continue
        cells = _split_cells(lines[i])
        if len(cells) != 7:
            raise ReviewError(
                f"进度表第 {i + 1} 行格式损坏（应为 7 列，实际 {len(cells)} 列）：{lines[i]}"
            )
        try:
            no = int(cells[0])
        except ValueError:
            raise ReviewError(
                f"进度表第 {i + 1} 行题号「{cells[0]}」不是有效整数：{lines[i]}"
            )
        if no in seen_nos:
            raise ReviewError(f"进度表第 {i + 1} 行出现重复题号 #{no}。")
        seen_nos.add(no)

        lvl = cells[4]
        if lvl not in VALID_LEVELS:
            raise ReviewError(
                f"进度表第 {i + 1} 行（#{no}）的「级」无效：{lvl!r}（应为 0–4 或 ✓）。"
            )

        rows.append({
            "line": i,
            "no": no,
            "zh": cells[1],
            "fr": cells[2],
            "point": cells[3],
            "lvl": lvl,
            "next": cells[5],
            "log": cells[6],
        })
        i += 1

    _validate_rows(rows, progress_path)
    return lines, nl, rows, True


def save(progress_path, lines, nl, rows):
    for r in rows:
        lines[r["line"]] = (
            f"| {r['no']} | {r['zh']} | {r['fr']} | {r['point']} | "
            f"{r['lvl']} | {r['next']} | {r['log']} |"
        )
    target = os.path.abspath(progress_path)
    target_dir = os.path.dirname(target)
    content = nl.join(lines)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=target_dir,
            prefix=".tmp_progress_",
            suffix=".md",
            delete=False,
        ) as tf:
            tmp_path = tf.name
            tf.write(content)
            tf.flush()
            os.fsync(tf.fileno())
        os.replace(tmp_path, target)
    except OSError as e:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise ReviewError(f"写入进度文件失败（原文件未改动）：{e}")


def last_missed(r):
    """上一次考是 no（✗）或 fuzzy（?）。"""
    return bool(r["log"]) and r["log"][-1] in "✗?"


def clean_essay_markup(s):
    """去掉批改删除线 ~~...~~，保留 ==...== 内的修订文本。"""
    s = re.sub(r"~~.*?~~", "", s)
    s = re.sub(r"==(.*?)==", r"\1", s)
    return s


def norm(s):
    s = clean_essay_markup(s)
    s = s.replace("’", "'").replace("\u00a0", " ").replace("\u202f", " ")
    s = re.sub(
        r"\b(c|d|j|l|m|n|s|t|qu|jusqu|lorsqu|puisqu|quelqu)'\s+",
        r"\1'",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(r"\s+([,.])", r"\1", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def not_in_essays(rows, essays_path):
    """规则 8：复习题的答案必须是学员作文里的原句（或原句里的一段）。
    返回 (essays_exists, active_count, bad_rows)。
    """
    active = [r for r in rows if "停出" not in r["log"]]
    if not active:
        return os.path.isfile(essays_path), 0, []
    if not os.path.isfile(essays_path):
        return False, len(active), []
    try:
        with open(essays_path, encoding="utf-8") as f:
            essays = norm(f.read())
    except UnicodeDecodeError:
        raise ReviewError(f"无法以 UTF-8 解码作文集文件：{essays_path}")
    except OSError as e:
        raise ReviewError(f"无法读取作文集文件 {essays_path}：{e}")

    bad = []
    for r in active:
        target = norm(r["fr"]).rstrip(" .!?")
        # Match complete words, including accents. French elisions such as l'été
        # still allow the independent word été after the apostrophe.
        if not target or not re.search(r"(?<!\w)" + re.escape(target) + r"(?!\w)", essays):
            bad.append(r)
    return True, len(active), bad


MARK_RE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})([✓✗?])")


def remaining_new(rows, today, limit):
    """按首次评分日期扣除当日额度。查询本身不消耗额度。"""
    day = fmt(today)
    used = 0
    for row in rows:
        first = MARK_RE.search(row["log"])
        if first and first.group(1) == day:
            used += 1
    return max(0, limit - used)


def _new_item_is_due(r, today):
    """未考过的新题：空日期表示尚未排期，可立即进入；明确日期到达后才进入。"""
    nxt = r["next"].strip()
    if nxt in ("", "—", "-"):
        return True
    return parse_date(nxt) <= today


def due(rows, today, n, max_items=None):
    """返回 (新题, 到期复习, 上次错或模糊的另加, 截取前总条数)。
    设定 --max 时按优先级截取：上次错/模糊（另加）> 到期复习 > 新题。
    """
    pool = [r for r in rows if "停出" not in r["log"]]
    active = [r for r in pool if r["lvl"] != "✓" and r["log"] and parse_date(r["next"]) <= today]
    extra = sorted((r for r in active if last_missed(r)), key=lambda r: r["no"])
    review = sorted(
        (r for r in active if not last_missed(r)),
        key=lambda r: (parse_date(r["next"]), r["no"]),
    )
    fresh = sorted(
        (r for r in pool if not r["log"] and _new_item_is_due(r, today)),
        key=lambda r: r["no"],
    )[:n]
    uncapped_total = len(fresh) + len(review) + len(extra)

    if max_items is not None:
        rem = max_items
        extra = extra[:rem]
        rem -= len(extra)
        review = review[:rem]
        rem -= len(review)
        fresh = fresh[:rem]

    return fresh, review, extra, uncapped_total


def run():
    _reconfigure_utf8()
    ap = argparse.ArgumentParser(
        description="开课复习的间隔重复工具：读写 学员/进度.md 中的复习表。"
    )
    ap.add_argument("cmd", choices=["due", "grade", "stats", "check"], help="要执行的子命令")
    ap.add_argument("marks", nargs="*", help="grade 子命令的评分项，格式：题号=ok|no|fuzzy")
    ap.add_argument(
        "--date",
        default=fmt(dt.date.today()),
        help="当前日期（YYYY-MM-DD，默认今天）",
    )
    ap.add_argument(
        "--n",
        type=int,
        default=3,
        help="每天最多出多少条新题（默认 3，仅针对未考过的新条目）",
    )
    ap.add_argument(
        "--max",
        type=int,
        default=None,
        dest="max_items",
        help="本次出题总条数上限（默认不限制）；设定时优先级：上次错/模糊 > 到期复习 > 新题",
    )
    ap.add_argument(
        "--student-dir",
        default=None,
        help="指定学员目录路径（默认使用脚本同级 ../学员/）",
    )
    ap.add_argument("--progress", default=None, help="显式指定 进度.md 路径")
    ap.add_argument("--essays", default=None, help="显式指定 作文集.md 路径")
    ap.add_argument("--retry", action="store_true", help="仅 grade：确认同一天对已评分题重新作答并再次计分")
    a = ap.parse_args()
    if a.retry and a.cmd != "grade":
        raise ReviewError("--retry 只适用于 grade。")

    if a.n < 0:
        raise ReviewError("参数 --n 不能为负数。")
    if a.max_items is not None and a.max_items < 0:
        raise ReviewError("参数 --max 不能为负数。")
    if a.cmd != "grade" and a.marks:
        raise ReviewError(f"{a.cmd} 命令不接受位置参数：{' '.join(a.marks)}")

    try:
        today = parse_date(a.date)
    except ValueError as e:
        raise ReviewError(str(e))
    date_str = fmt(today)

    progress_path, essays_path = resolve_paths(a.student_dir, a.progress, a.essays)
    lines, nl, rows, has_header = load(progress_path)
    file_exists = lines is not None

    if not file_exists or not has_header or not rows:
        if a.cmd == "grade":
            if not file_exists:
                raise ReviewError(f"未找到进度文件（{progress_path}），无法记录评分。")
            if not has_header:
                raise ReviewError(f"进度文件（{progress_path}）中未找到复习表头，无法记录评分。")
            raise ReviewError("复习表为空，没有任何可评分的条目（未修改进度文件）。")

        if a.cmd == "due":
            if not file_exists:
                print(f"提示：未找到进度文件（{progress_path}），暂无复习记录。")
            elif not has_header:
                print(f"提示：进度文件（{progress_path}）中暂无复习表，当前共 0 句。")
            print(f"{date_str}：新题 0 句 + 到期复习 0 句 + 上次错 / 模糊 0 句（共 0 句，计时按句数算）")
            return
        if a.cmd == "check":
            if not file_exists:
                print(f"暂无复习记录（未找到进度文件：{progress_path}），无需核验。")
            elif not has_header:
                print("暂无复习表，无需核验。")
            else:
                print("暂无复习记录，无需核验。")
            return
        # stats
        if not file_exists:
            print(f"暂无复习记录（未找到进度文件：{progress_path}）。")
        elif not has_header:
            print("暂无复习记录（进度文件中尚未建立复习表）。")
        else:
            print("暂无复习记录（复习表为空，共 0 条）。")
        return

    by_no = {r["no"]: r for r in rows}

    due_rows = rows
    if a.cmd in ("check", "due"):
        essays_exists, active_count, bad = not_in_essays(rows, essays_path)
        if not essays_exists:
            if a.cmd == "check":
                if active_count > 0:
                    print(f"⚠ 未找到作文集文件（{essays_path}），无法核验 {active_count} 条复习答案是否出自作文集。")
                else:
                    print(f"⚠ 未找到作文集文件（{essays_path}），无法核验（当前所有条目均已标停出）。")
                return
            if active_count > 0:
                print(f"⚠ 未找到作文集文件（{essays_path}），无法核验复习答案是否出自作文集。")
        else:
            if a.cmd == "check" or bad:
                if bad:
                    with open(essays_path, encoding="utf-8") as f:
                        if not norm(f.read()):
                            print(f"⚠ 作文集文件（{essays_path}）为空，以下有效复习答案均未在其中找到。")
                for r in bad:
                    print(f"⚠ #{r['no']} 答案不在作文集里：{r['fr']}")
                if a.cmd == "check":
                    print("全部在作文集里" if not bad else f"共 {len(bad)} 条：换成作文原句，或在记录里标停出")
                    return
                if bad:
                    bad_nos = {r["no"] for r in bad}
                    due_rows = [r for r in rows if r["no"] not in bad_nos]
                    print(
                        "已从本次出题队列排除答案未在作文集中找到的题号："
                        + "、".join(f"#{no}" for no in sorted(bad_nos))
                    )

    if a.cmd == "due":
        # 原句校验在 due() 内部执行 --max 截取之前完成，异常题不会占用名额。
        fresh, review, extra, uncapped_total = due(due_rows, today, remaining_new(rows, today, a.n), a.max_items)
        total = len(fresh) + len(review) + len(extra)
        cap_note = f"；已按 --max {a.max_items} 截取，原共 {uncapped_total} 句" if (a.max_items is not None and total < uncapped_total) else ""
        print(
            f"{date_str}：新题 {len(fresh)} 句 + 到期复习 {len(review)} 句 + "
            f"上次错 / 模糊 {len(extra)} 句（共 {total} 句，计时按句数算{cap_note}）"
        )
        for label, group in (("新题", fresh), ("到期", review), ("另加", extra)):
            for r in group:
                print(f"[{label}] #{r['no']}（级 {r['lvl']}）{r['zh']}\n    答案：{r['fr']}\n    考点：{r['point']}")
    elif a.cmd == "grade":
        if not a.marks:
            raise ReviewError("请提供至少一条评分记录，例如：3=ok 7=no 12=fuzzy（未修改进度文件）。")

        parsed_marks = []
        seen_marks = {}
        for m in a.marks:
            if "=" not in m or m.count("=") != 1:
                raise ReviewError(f"评分格式无效「{m}」（应为 题号=ok/no/fuzzy，未修改进度文件）。")
            no_str, res = m.split("=")
            try:
                no = int(no_str.strip())
            except ValueError:
                raise ReviewError(f"题号无效「{no_str}」（应为整数，未修改进度文件）。")
            if no not in by_no:
                raise ReviewError(f"找不到题号 #{no}，未修改进度文件。")
            res = res.strip()
            if res not in ("ok", "no", "fuzzy"):
                raise ReviewError(f"不认识的结果：{m}（请用 ok / no / fuzzy，未修改进度文件）。")
            if no in seen_marks:
                raise ReviewError(
                    f"同一条 grade 命令中题号 #{no} 重复出现"
                    f"（{seen_marks[no]} 与 {m}），未修改进度文件。"
                )
            seen_marks[no] = m
            parsed_marks.append((no, res))

        if not a.retry:
            repeated = [str(no) for no, _ in parsed_marks
                        if any(day == date_str for day, _ in MARK_RE.findall(by_no[no]["log"]))]
            if repeated:
                raise ReviewError(
                    f"{date_str} 已评分的题号：{', '.join(repeated)}。整批未修改。"
                    "仅在重新作答后，单独用 grade --retry 提交复练题。"
                )

        messages = []
        for no, res in parsed_marks:
            r = by_no[no]
            lvl = 0 if r["lvl"] == "✓" else int(r["lvl"])
            if res == "ok" and r["lvl"] == "✓":
                tag = "✓"
            elif res == "ok":
                lvl += 1
                if lvl > 4:
                    r["lvl"], r["next"] = "✓", "—"
                else:
                    r["lvl"], r["next"] = str(lvl), fmt(today + dt.timedelta(days=GAPS[lvl]))
                tag = "✓"
            elif res == "no":
                r["lvl"], r["next"], tag = "0", fmt(today + dt.timedelta(days=1)), "✗"
            else:  # fuzzy
                r["next"], tag = fmt(today + dt.timedelta(days=1)), "?"
            r["log"] = (r["log"] + " " if r["log"] else "") + f"{date_str}{tag}"
            messages.append(f"#{r['no']} → 级 {r['lvl']}，下次 {r['next']}")

        save(progress_path, lines, nl, rows)
        for message in messages:
            print(message)
    else:  # stats
        levels = {}
        for r in rows:
            levels[r["lvl"]] = levels.get(r["lvl"], 0) + 1
        print("各级条数：", "  ".join(f"级 {k}: {v}" for k, v in sorted(levels.items())))
        for k in range(7):
            d = today + dt.timedelta(days=k)
            cnt = sum(
                1
                for r in rows
                if r["lvl"] != "✓"
                and r["log"]
                and "停出" not in r["log"]
                and parse_date(r["next"]) == d
            )
            print(f"  {fmt(d)} 到期 {cnt} 条")
        new_rows = [r for r in rows if not r["log"]]
        due_new_cnt = sum(1 for r in new_rows if _new_item_is_due(r, today))
        future_new_cnt = len(new_rows) - due_new_cnt
        new_note = f"（当前可出 {due_new_cnt} 条，未来排期 {future_new_cnt} 条）" if future_new_cnt else ""
        print(f"  还没考过的新条目：{len(new_rows)} 条{new_note}")


def main():
    try:
        run()
    except ReviewError as e:
        print(f"错误：{e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
