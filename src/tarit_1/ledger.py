"""智能记账程序（命令行版）。

记账格式：类型 金额 [类别] [备注]
    类型：收入 / 支出
    例：收入 5000 工资 五月薪资
        支出 128 餐饮 同事聚餐

指令：查询余额、本月汇总、导出数据、删除记录 <序号>、帮助、退出
"""

from __future__ import annotations

import http.client
import json
import os
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from pathlib import Path

INCOME = "收入"
EXPENSE = "支出"
FALLBACK_CATEGORY = "未分类"
BEIJING = timezone(timedelta(hours=8))
CENT = Decimal("0.01")

DATA_FILE = Path(
    os.environ.get("TARIT_LEDGER_FILE")
    or (Path.home() / ".tarit_ledger" / "records.json")
)

LINE = "─" * 60
CURRENCY = "¥"


# ────────────────────────────── 工具函数 ──────────────────────────────


def fmt_money(value: Decimal) -> str:
    """金额格式化：¥1,234.50 / -¥12.00。"""
    sign = "-" if value < 0 else ""
    return f"{sign}{CURRENCY}{abs(value):,.2f}"


def text_width(text: str) -> int:
    """按终端显示宽度计算字符串长度（中文占 2 格）。"""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def pad(text: str, width: int) -> str:
    return text + " " * max(0, width - text_width(text))


def escape_cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def parse_amount(raw: str) -> Decimal:
    cleaned = raw.replace(",", "").replace("，", "").lstrip("¥￥")
    try:
        amount = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"金额「{raw}」不是有效数字，例：128 或 128.50") from exc
    if not amount.is_finite() or amount <= 0:
        raise ValueError("金额必须是大于 0 的数字")
    return amount.quantize(CENT)


def totals(records: list[dict]) -> tuple[Decimal, Decimal]:
    """返回（收入合计, 支出合计）。"""
    income = sum(
        (Decimal(r["amount"]) for r in records if r["type"] == INCOME),
        Decimal("0"),
    )
    expense = sum(
        (Decimal(r["amount"]) for r in records if r["type"] == EXPENSE),
        Decimal("0"),
    )
    return income, expense


def category_totals(records: list[dict], kind: str) -> list[tuple[str, Decimal]]:
    sums: dict[str, Decimal] = {}
    for record in records:
        if record["type"] != kind:
            continue
        category = record["category"]
        sums[category] = sums.get(category, Decimal("0")) + Decimal(record["amount"])
    return sorted(sums.items(), key=lambda item: item[1], reverse=True)


# ────────────────────────────── 联网时间 ──────────────────────────────


class NetworkClock:
    """启动时通过 HTTP 响应头校准北京时间，失败则降级为本机时间。"""

    def __init__(self) -> None:
        self._offset = timedelta(0)
        self.source = "本机时间"

    def sync(self) -> None:
        for host in ("www.baidu.com", "www.aliyun.com"):
            try:
                conn = http.client.HTTPSConnection(host, timeout=2)
                conn.request("HEAD", "/", headers={"User-Agent": "tarit-ledger/1.0"})
                response = conn.getresponse()
                raw_date = response.getheader("Date")
                conn.close()
                if not raw_date:
                    continue
                remote = parsedate_to_datetime(raw_date)
                if remote.tzinfo is None:
                    remote = remote.replace(tzinfo=timezone.utc)
                remote = remote.astimezone(BEIJING).replace(tzinfo=None)
                self._offset = remote - datetime.now()
                self.source = f"网络时间 · {host}"
                return
            except (OSError, ValueError):
                continue
        self._offset = timedelta(0)
        self.source = "本机时间（联网失败，已降级）"

    def now(self) -> datetime:
        return datetime.now() + self._offset


# ────────────────────────────── 数据存取 ──────────────────────────────


def load_records() -> list[dict]:
    if not DATA_FILE.exists():
        return []
    return json.loads(DATA_FILE.read_text(encoding="utf-8"))


def save_records(records: list[dict]) -> None:
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = DATA_FILE.with_name(DATA_FILE.name + ".tmp")
    tmp.write_text(
        json.dumps(records, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp, DATA_FILE)


# ────────────────────────────── 记账逻辑 ──────────────────────────────


def parse_entry(text: str) -> dict:
    parts = text.split()
    if len(parts) < 2:
        raise ValueError("格式：类型 金额 [类别] [备注]，例如：支出 128 餐饮 同事聚餐")
    kind = parts[0]
    if kind not in (INCOME, EXPENSE):
        raise ValueError(f"类型只能是「{INCOME}」或「{EXPENSE}」，例：支出 128 餐饮 同事聚餐")
    amount = parse_amount(parts[1])
    rest = parts[2:]
    return {
        "type": kind,
        "amount": amount,
        "category": rest[0] if rest else FALLBACK_CATEGORY,
        "note": " ".join(rest[1:]),
    }


def add_record(records: list[dict], clock: NetworkClock, fields: dict) -> None:
    record = {
        "id": max((r["id"] for r in records), default=0) + 1,
        "type": fields["type"],
        "amount": str(fields["amount"]),
        "category": fields["category"],
        "note": fields["note"],
        "date": clock.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    records.append(record)
    save_records(records)

    arrow = "▲" if record["type"] == INCOME else "▼"
    detail = f"{record['category']}" + (f"  ·  {record['note']}" if record["note"] else "")
    print(f"√ 已记录 {arrow} {record['type']} {fmt_money(fields['amount'])}  [{detail}]")
    print(f"  序号 {record['id']}  ｜  时间 {record['date']}")
    print_totals(records)


def print_totals(records: list[dict]) -> None:
    income, expense = totals(records)
    print(
        f"★ 收入合计 {fmt_money(income)}  ｜  "
        f"支出合计 {fmt_money(expense)}  ｜  "
        f"余额 {fmt_money(income - expense)}"
    )


# ────────────────────────────── 指令实现 ──────────────────────────────


def show_balance(records: list[dict]) -> None:
    income, expense = totals(records)
    print(LINE)
    print("★ 账户余额")
    print(f"  ● 收入合计   {fmt_money(income)}")
    print(f"  ● 支出合计   {fmt_money(expense)}")
    print(f"  ● 可用余额   {fmt_money(income - expense)}")
    print(f"  ● 记录条数   {len(records)} 条")
    print(LINE)


def show_monthly(records: list[dict], clock: NetworkClock) -> None:
    now = clock.now()
    month = now.strftime("%Y-%m")
    month_records = [r for r in records if r["date"].startswith(month)]

    print(LINE)
    print(f"★ {now.strftime('%Y 年 %m 月')} 月度汇总")
    if not month_records:
        print("  本月暂无记录。")
        print(LINE)
        return

    income, expense = totals(month_records)
    print(f"  ● 收入合计   {fmt_money(income)}")
    print(f"  ● 支出合计   {fmt_money(expense)}")
    print(f"  ● 本月结余   {fmt_money(income - expense)}")

    for kind in (INCOME, EXPENSE):
        rows = category_totals(month_records, kind)
        if not rows:
            continue
        kind_total = sum((value for _, value in rows), Decimal("0"))
        top = rows[0][1]
        width = max(text_width(category) for category, _ in rows)
        print(f"  ◆ {kind}分类占比（饼图 · 文字版）")
        for category, value in rows:
            percent = value / kind_total * 100
            bar_len = max(1, round(float(value / top) * 20))
            bar = "█" * bar_len
            print(
                f"    {pad(category, width)}  {fmt_money(value):>14}  "
                f"{percent:5.1f}%  {bar}"
            )
    print(LINE)


def export_markdown(records: list[dict], clock: NetworkClock) -> None:
    print(LINE)
    print(f"★ 全部记录导出（{len(records)} 条）  生成时间 {clock.now():%Y-%m-%d %H:%M:%S}")
    print(LINE)
    if not records:
        print("  暂无记录。")
        print(LINE)
        return

    print("| 序号 | 类型 | 金额 | 类别 | 备注 | 日期 |")
    print("| ---: | :---: | ---: | :--- | :--- | :--- |")
    for record in sorted(records, key=lambda r: r["id"]):
        print(
            f"| {record['id']} | {record['type']} | "
            f"{Decimal(record['amount']):,.2f} | "
            f"{escape_cell(record['category'])} | "
            f"{escape_cell(record['note'])} | {record['date']} |"
        )

    income, expense = totals(records)
    print()
    print(
        f"合计：收入 {fmt_money(income)}，支出 {fmt_money(expense)}，"
        f"余额 {fmt_money(income - expense)}"
    )
    print("提示：复制上方 Markdown 表格粘贴到 Excel；若未自动分列，可用「数据 → 分列」按 | 分隔。")
    print(LINE)


def delete_record(records: list[dict], arg: str) -> None:
    if not arg:
        raise ValueError("用法：删除记录 <序号>，例如：删除记录 3")
    try:
        target = int(arg)
    except ValueError as exc:
        raise ValueError("序号必须是整数，例如：删除记录 3") from exc

    for index, record in enumerate(records):
        if record["id"] != target:
            continue
        records.pop(index)
        save_records(records)
        detail = record["category"] + (f" · {record['note']}" if record["note"] else "")
        print(
            f"√ 已删除序号 {target}：{record['type']} "
            f"{fmt_money(Decimal(record['amount']))}  [{detail}]  {record['date']}"
        )
        print_totals(records)
        return

    raise ValueError(f"未找到序号为 {target} 的记录，可先执行「导出数据」查看序号")


def print_help() -> None:
    print(LINE)
    print("★ 使用说明")
    print("  记账格式：类型 金额 [类别] [备注]")
    print("    收入 5000 工资 五月薪资")
    print("    支出 128 餐饮 同事聚餐")
    print("  指令：")
    print("    查询余额            查看当前可用资金")
    print("    本月汇总            本月收支总额 + 分类占比图")
    print("    导出数据            生成 Markdown 表格（可复制到 Excel）")
    print("    删除记录 <序号>     例如：删除记录 3")
    print("    帮助 / 退出")
    print(LINE)


# ────────────────────────────── 交互入口 ──────────────────────────────


def print_banner(clock: NetworkClock, records: list[dict]) -> None:
    print(LINE)
    print("★ 智能记账本 · 自动总账 ★")
    print(f"  ● 当前时间  {clock.now():%Y-%m-%d %H:%M:%S}（{clock.source}）")
    print(f"  ● 数据文件  {DATA_FILE}")
    print(f"  ● 已有记录  {len(records)} 条")
    print(LINE)
    print("  → 记账：类型 金额 [类别] [备注]    例：支出 128 餐饮 同事聚餐")
    print("  → 指令：查询余额 / 本月汇总 / 导出数据 / 删除记录 序号")
    print("  →      帮助 / 退出")
    print(LINE)
    print_totals(records)


def handle(text: str, records: list[dict], clock: NetworkClock) -> bool:
    """处理一行输入；返回 False 表示退出程序。"""
    text = text.replace("\u3000", " ").strip()
    if not text:
        return True

    parts = text.split(maxsplit=1)
    command = parts[0]
    arg = parts[1].strip() if len(parts) > 1 else ""

    if command in ("退出", "exit", "quit", "q"):
        print(f"★ 再见！数据已保存在：{DATA_FILE}")
        return False
    if command == "帮助":
        print_help()
    elif command == "查询余额":
        show_balance(records)
    elif command == "本月汇总":
        show_monthly(records, clock)
    elif command == "导出数据":
        export_markdown(records, clock)
    elif command == "删除记录":
        delete_record(records, arg)
    elif command in (INCOME, EXPENSE):
        add_record(records, clock, parse_entry(text))
    else:
        print(f"× 无法识别的输入：「{text}」")
        print("  记账格式：类型 金额 [类别] [备注]，例：支出 128 餐饮 同事聚餐")
        print("  输入「帮助」查看全部指令。")
    return True


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass

    clock = NetworkClock()
    clock.sync()

    try:
        records = load_records()
    except (OSError, json.JSONDecodeError) as exc:
        print(f"× 无法读取数据文件 {DATA_FILE}：{exc}")
        return

    print_banner(clock, records)

    while True:
        try:
            line = input("记账> ")
        except (EOFError, KeyboardInterrupt):
            print(f"\n★ 已退出，数据保存在：{DATA_FILE}")
            break
        try:
            if not handle(line, records, clock):
                break
        except ValueError as exc:
            print(f"× {exc}")
        except OSError as exc:
            print(f"× 数据保存失败：{exc}")
