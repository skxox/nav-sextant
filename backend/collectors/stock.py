"""个股行情采集（下钻用）：重仓股点击后的最小详情数据。

- 日线收盘序列（东财 stock_zh_a_hist，前复权）
- 名称：优先库内季报 stock_name（零网络），接口名兜底（东财限流时容忍缺失）
"""
from __future__ import annotations

import logging

import pandas as pd

logger = logging.getLogger(__name__)


def fetch_stock_daily(code: str, days: int = 120) -> pd.DataFrame:
    """个股日行情（前复权）。返回列: trade_date, open, close, high, low, volume（升序）。"""
    import akshare as ak
    from datetime import date, timedelta
    start = (date.today() - timedelta(days=max(days * 2, 90))).strftime("%Y%m%d")
    end = date.today().strftime("%Y%m%d")
    df = ak.stock_zh_a_hist(symbol=code, period="daily",
                            start_date=start, end_date=end, adjust="qfq")
    if df is None or df.empty:
        return pd.DataFrame(columns=["trade_date", "open", "close", "high", "low", "volume"])
    df = df.rename(columns={"日期": "trade_date", "开盘": "open", "收盘": "close",
                            "最高": "high", "最低": "low", "成交量": "volume"})
    df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce").dt.strftime("%Y-%m-%d")
    df = df.dropna(subset=["trade_date", "close"]).tail(days)
    return df[["trade_date", "open", "close", "high", "low", "volume"]]


def fetch_stock_name(code: str) -> str | None:
    """个股名称（东财 individual info）；限流/失败返回 None（调用方用库内名称兜底）。"""
    try:
        import akshare as ak
        info = ak.stock_individual_info_em(symbol=code)
        row = info[info["item"] == "股票简称"]
        return str(row["value"].iloc[0]) if not row.empty else None
    except Exception as e:  # noqa: BLE001
        logger.warning("个股名称获取失败 %s（可能限流）: %s", code, e)
        return None
