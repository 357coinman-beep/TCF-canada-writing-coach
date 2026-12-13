"""按本课程使用的词数统计规则统计法语作文词数。

规则：题目、称呼、签名都算；撇号连写（j'ai、d'abord）算一个词；
连字符拆开（chefs-d'œuvre 算两个）；单独的标点（« » : ! ?）不算。

用法：
    python 工具/词数.py 文件.txt      # 数整个文件
    python 工具/词数.py               # 从标准输入读
每段（空行或换行分开）单独报一个数，最后报总数。
"""
import argparse
import os
import re
import sys


def count(text: str) -> int:
    text = re.sub(r"[-‐‑–]", " ", text)          # 连字符拆开
    tokens = text.split()
    return sum(1 for t in tokens if re.search(r"[0-9A-Za-zÀ-ÿŒœ]", t))


def _reconfigure_utf8() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def main() -> None:
    _reconfigure_utf8()
    ap = argparse.ArgumentParser(description="按本课程词数统计规则统计法语作文词数")
    ap.add_argument("file", nargs="?", help="待统计的 UTF-8 文本文件路径；省略则从标准输入读取")
    args = ap.parse_args()

    if args.file is not None:
        path = os.path.abspath(args.file)
        if not os.path.isfile(path):
            print(f"错误：找不到文件：{args.file}", file=sys.stderr)
            sys.exit(1)
        try:
            with open(path, encoding="utf-8-sig") as f:
                text = f.read()
        except UnicodeDecodeError:
            print(f"错误：文件不是有效的 UTF-8 编码：{args.file}", file=sys.stderr)
            sys.exit(1)
        except OSError as e:
            print(f"错误：无法读取文件 {args.file}：{e}", file=sys.stderr)
            sys.exit(1)
    else:
        text = sys.stdin.read()

    lines = [l for l in text.splitlines() if l.strip()]
    for l in lines:
        print(f"{count(l):>4}  {l[:40]}")
    print(f"总计 {count(text)} 词")


if __name__ == "__main__":
    main()
