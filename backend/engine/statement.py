"""对账单文件导入（CSV/Excel，ROADMAP E 组·导入扩展）：精度最高的入账路径。

券商/基金平台（天天基金、支付宝、华泰等）导出的交割单/交易记录文件，
字段天然结构化、零识别误差。本模块做三件事：

1. 载入：CSV 自动嗅探分隔符与编码（utf-8-sig / utf-8 / gbk，国内导出
   常见 GBK），Excel 走 openpyxl；取第一个工作表。
2. 列映射：按表头模糊匹配——日期（*日期/*时间）、动作（*业务/*操作/
   *类型/*方向）、金额（*金额，排除手续费列）、手续费（*手续费/*费用）、
   基金代码（*代码）、基金名称（*名称，用于无代码列时按名称解析）。
3. 行分类：申购/买入 → BUY，赎回/卖出 → SELL（交 engine._import_trades
   写决策日志，防重复用）；现金分红 → fund_dividends（UNIQUE 天然幂等）；
   红利再投/其它类型 → skipped 并注明原因（再投请在账户核算手动登记）。

基金代码缺失的行用「基金名称 → 已配置基金名」精确匹配解析；仍无法
确定的行进 skipped。
"""
from __future__ import annotations

import io
import re

import pandas as pd

from ..db import Database

_AMOUNT_STRIP = re.compile(r"[¥￥,\s]")


def _load_dataframe(raw: bytes, filename: str) -> pd.DataFrame:
    """按扩展名载入 CSV/Excel；CSV 嗅探分隔符并依次尝试常见编码。"""
    suffix = filename.lower().rsplit(".", 1)[-1]
    if suffix in ("xlsx", "xls"):
        return pd.read_excel(io.BytesIO(raw), sheet_name=0)
    last_err: Exception | None = None
    for encoding in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return pd.read_csv(io.BytesIO(raw), sep=None, engine="python",
                               encoding=encoding)
        except UnicodeDecodeError as e:
            last_err = e
    raise ValueError(f"无法识别文件编码（已尝试 utf-8/utf-8-sig/gbk）：{last_err}")


def _find_column(columns: list[str], keywords: tuple[str, ...],
                 exclude: tuple[str, ...] = ()) -> str | None:
    """表头模糊匹配：包含任一关键词且不包含排除词；返回原始列名。"""
    for col in columns:
        c = str(col).strip()
        if any(k in c for k in keywords) and not any(x in c for x in exclude):
            return col
    return None


def _clean_amount(v) -> float | None:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    s = _AMOUNT_STRIP.sub("", str(v))
    if not s or s in ("-", "--"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _classify_action(action: str) -> str | None:
    """业务名称 → BUY / SELL / dividend / None（不识别）。"""
    a = str(action)
    if any(k in a for k in ("申购", "买入", "定投", "定期定额", "buy")):
        return "BUY"
    if any(k in a for k in ("赎回", "卖出", "sell")):
        return "SELL"
    if "分红" in a and "再" not in a:
        return "dividend"
    return None


def parse_statement(db: Database, raw: bytes, filename: str
                    ) -> dict:
    """解析对账单 → 结构化行。

    返回 {"trades": [...], "dividends": [...], "skipped": [...],
          "columns": {映射结果}, "total": 行数}；
    trades/dividends 由调用方分别写入 executions / fund_dividends。
    """
    df = _load_dataframe(raw, filename)
    columns = [str(c).strip() for c in df.columns]
    col_date = _find_column(columns, ("日期", "时间"))
    col_action = _find_column(columns, ("业务", "操作", "类型", "方向"))
    col_amount = _find_column(columns, ("金额",), exclude=("手续费", "费用"))
    col_fee = _find_column(columns, ("手续费", "费用"))
    col_code = _find_column(columns, ("代码",))
    col_name = _find_column(columns, ("名称",), exclude=("基金公司",))

    missing = [need for need, col in
               (("日期", col_date), ("业务/操作", col_action), ("金额", col_amount)) if col is None]
    if missing:
        raise ValueError(f"对账单缺少关键列：{'、'.join(missing)}（现有列：{'、'.join(columns)}）")

    # 名称 → 代码 候选表（fund_config + fund_pool 名称，精确/包含匹配）
    name_to_code: dict[str, str] = {}
    for r in db.query(
            "SELECT code, name FROM fund_config"):
        name_to_code[str(r["name"])] = str(r["code"])
    if col_name is None and col_code is None:
        raise ValueError("对账单缺少「基金代码」与「基金名称」列，无法定位基金")

    trades: list[dict] = []
    dividends: list[dict] = []
    skipped: list[str] = []
    total = 0

    for _, row in df.iterrows():
        total += 1
        code = None
        if col_code:
            raw_code = str(row[df.columns[columns.index(col_code)]] or "").strip()
            m = re.search(r"\d{6}", raw_code)
            code = m.group(0) if m else None
        name = str(row[df.columns[columns.index(col_name)]]) if col_name else ""
        if code is None and name:
            code = name_to_code.get(name.strip()) or next(
                (c for n, c in name_to_code.items() if n and (n in name or name in n)), None)
        if code is None:
            skipped.append(f"{name or '（无基金标识）'}：无法解析基金代码")
            continue

        action_raw = str(row[df.columns[columns.index(col_action)]])
        kind = _classify_action(action_raw)
        amount = _clean_amount(row[df.columns[columns.index(col_amount)]])
        fee = _clean_amount(row[df.columns[columns.index(col_fee)]]) if col_fee else 0.0
        try:
            date = pd.to_datetime(row[df.columns[columns.index(col_date)]]).strftime("%Y-%m-%d")
        except Exception:  # noqa: BLE001
            skipped.append(f"{code} {name}：日期无法解析（{action_raw[:12]}）")
            continue

        if kind in ("BUY", "SELL"):
            if amount is None or amount <= 0:
                skipped.append(f"{code} {date} {action_raw}：金额无效")
                continue
            trades.append({"fund_code": code, "exec_date": date, "action": kind,
                           "amount": amount, "fee": fee or 0.0})
        elif kind == "dividend":
            if amount is None or amount <= 0:
                skipped.append(f"{code} {date} 分红：金额无效")
                continue
            dividends.append({"fund_code": code, "event_date": date, "type": "cash",
                              "cash_amount": amount})
        else:
            skipped.append(f"{code} {date}「{action_raw.strip()[:16]}」：暂不支持的业务类型"
                           "（红利再投请在账户核算手动登记）")
    return {"trades": trades, "dividends": dividends, "skipped": skipped,
            "columns": {"date": col_date, "action": col_action, "amount": col_amount,
                        "fee": col_fee, "code": col_code, "name": col_name},
            "total": total}
