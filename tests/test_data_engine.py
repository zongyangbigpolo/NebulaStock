"""数据引擎属性测试。"""

import sqlite3
import tempfile
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from hypothesis import given, settings as h_settings
from hypothesis import strategies as st

from nebula_stock.core.config import Settings
from nebula_stock.data.engine import DataEngine


def make_engine_in(tmp_dir: str) -> tuple[DataEngine, Settings]:
    """创建使用临时数据库的 DataEngine 实例。"""
    settings = Settings(
        db_path=str(Path(tmp_dir) / "test.db"),
        start_date="2024-01-01",
        feishu_webhook_url="https://example.com/hook",
    )
    engine = DataEngine(settings)
    return engine, settings


# Property 4: (symbol, date) 唯一约束防止重复写入
@given(
    symbol=st.text(min_size=6, max_size=6, alphabet="0123456789"),
    trade_date=st.dates(min_value=date(2024, 1, 1), max_value=date(2025, 12, 31)),
)
@h_settings(max_examples=50, deadline=None)
def test_unique_symbol_date_constraint(symbol: str, trade_date: date) -> None:
    """相同 (symbol, date) 插入两次，数据库中该组合记录数应保持为 1。"""
    with tempfile.TemporaryDirectory() as tmp_dir:
        engine, _ = make_engine_in(tmp_dir)
        row = {
            "symbol": symbol, "date": str(trade_date),
            "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5,
            "volume": 1000.0, "turnover": 10500.0,
        }
        df = pd.DataFrame([row])
        with sqlite3.connect(engine.db_path) as conn:
            df.to_sql("stock_daily", conn, if_exists="append", index=False, method="multi")
            try:
                df.to_sql("stock_daily", conn, if_exists="append", index=False, method="multi")
            except sqlite3.IntegrityError:
                pass
            count = conn.execute(
                "SELECT COUNT(*) FROM stock_daily WHERE symbol=? AND date=?",
                (symbol, str(trade_date)),
            ).fetchone()[0]
        assert count == 1


def test_upsert_stock_daily_does_not_delete_other_symbols_same_date() -> None:
    """按 (symbol, date) upsert 时，不应删除同一交易日的其他股票。"""
    with tempfile.TemporaryDirectory() as tmp_dir:
        engine, _ = make_engine_in(tmp_dir)
        original_rows = pd.DataFrame([
            {
                "symbol": "000001", "date": "2026-05-07",
                "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5,
                "volume": 1000.0, "turnover": 10500.0,
                "pe_ttm": 5.0, "pb_mrq": 1.0, "ps_ttm": 2.0,
            },
            {
                "symbol": "600519", "date": "2026-05-07",
                "open": 20.0, "high": 21.0, "low": 19.0, "close": 20.5,
                "volume": 2000.0, "turnover": 41000.0,
                "pe_ttm": 25.0, "pb_mrq": 8.0, "ps_ttm": 12.0,
            },
        ])
        engine._upsert_stock_daily(original_rows)

        update_rows = pd.DataFrame([
            {
                "symbol": "000001", "date": "2026-05-07",
                "open": 12.0, "high": 13.0, "low": 11.0, "close": 12.5,
                "volume": 3000.0, "turnover": 37500.0,
                "pe_ttm": 6.0, "pb_mrq": 1.1, "ps_ttm": 2.1,
            },
        ])
        engine._upsert_stock_daily(update_rows)

        with sqlite3.connect(engine.db_path) as conn:
            rows_count = conn.execute(
                "SELECT COUNT(*) FROM stock_daily WHERE date = '2026-05-07'"
            ).fetchone()[0]
            updated_close = conn.execute(
                "SELECT close FROM stock_daily WHERE symbol = '000001' AND date = '2026-05-07'"
            ).fetchone()[0]
            untouched_close = conn.execute(
                "SELECT close FROM stock_daily WHERE symbol = '600519' AND date = '2026-05-07'"
            ).fetchone()[0]

    assert rows_count == 2
    assert updated_close == pytest.approx(12.5)
    assert untouched_close == pytest.approx(20.5)


def test_latest_daily_coverage_counts_latest_date_symbols() -> None:
    """最新交易日覆盖统计应显示最新日期及该日股票覆盖数。"""
    with tempfile.TemporaryDirectory() as tmp_dir:
        engine, _ = make_engine_in(tmp_dir)
        rows = pd.DataFrame([
            {
                "symbol": "000001", "date": "2026-05-06",
                "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5,
                "volume": 1000.0, "turnover": 10500.0,
                "pe_ttm": 5.0, "pb_mrq": 1.0, "ps_ttm": 2.0,
            },
            {
                "symbol": "600519", "date": "2026-05-06",
                "open": 20.0, "high": 21.0, "low": 19.0, "close": 20.5,
                "volume": 2000.0, "turnover": 41000.0,
                "pe_ttm": 25.0, "pb_mrq": 8.0, "ps_ttm": 12.0,
            },
            {
                "symbol": "000001", "date": "2026-05-07",
                "open": 12.0, "high": 13.0, "low": 11.0, "close": 12.5,
                "volume": 3000.0, "turnover": 37500.0,
                "pe_ttm": 6.0, "pb_mrq": 1.1, "ps_ttm": 2.1,
            },
        ])
        engine._upsert_stock_daily(rows)

        coverage = engine.get_latest_daily_coverage()

    assert coverage == {
        "latest_date": "2026-05-07",
        "latest_symbols": 1,
        "total_symbols": 2,
    }


def test_get_missing_daily_symbols_returns_active_a_shares_without_daily() -> None:
    """缺失日线补偿列表只包含在市 A 股且 stock_daily 无记录的股票。"""
    with tempfile.TemporaryDirectory() as tmp_dir:
        engine, _ = make_engine_in(tmp_dir)
        with sqlite3.connect(engine.db_path) as conn:
            conn.executemany(
                """
                INSERT INTO stock_basic (symbol, name, status, stock_type)
                VALUES (?, ?, ?, ?)
                """,
                [
                    ("000001", "平安银行", "1", "1"),
                    ("300530", "领湃科技", "1", "1"),
                    ("600519", "贵州茅台", "1", "1"),
                    ("510300", "沪深300ETF", "1", "2"),
                    ("000002", "退市样本", "0", "1"),
                ],
            )
            conn.execute(
                """
                INSERT INTO stock_daily (
                    symbol, date, open, high, low, close, volume, turnover,
                    pe_ttm, pb_mrq, ps_ttm
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("000001", "2026-05-08", 10, 11, 9, 10.5, 1000, 10500, 5, 1, 2),
            )
            conn.commit()

        missing = engine.get_missing_daily_symbols()

    assert missing == ["300530", "600519"]


def test_stage_2_to_5_tables_are_initialized() -> None:
    """阶段 2/4/5 新增表应随 DataEngine 初始化自动创建。"""
    with tempfile.TemporaryDirectory() as tmp_dir:
        engine, _ = make_engine_in(tmp_dir)
        expected_tables = {
            "stock_basic",
            "stock_industry_map",
            "stock_valuation_snapshot",
            "stock_balance_sheet",
            "stock_cashflow",
            "stock_dividend",
            "market_context",
            "industry_cycle_context",
        }
        with sqlite3.connect(engine.db_path) as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }

    assert expected_tables <= tables
