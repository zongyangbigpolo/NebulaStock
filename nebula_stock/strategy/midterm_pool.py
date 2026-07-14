"""基础版中线四池选股报告。"""

import sqlite3
from datetime import date
from pathlib import Path

import pandas as pd

from nebula_stock.core.logger import get_logger
from nebula_stock.data.engine import DataEngine

logger = get_logger(__name__)


class MidtermPoolReport:
    """基于已入库数据生成 A/B/C/D 四池基础报告。"""

    def __init__(self, engine: DataEngine) -> None:
        self.engine = engine

    def _load_universe(self) -> pd.DataFrame:
        with sqlite3.connect(self.engine.db_path) as conn:
            return pd.read_sql(
                """
                WITH latest_valuation AS (
                    SELECT v.*
                    FROM stock_valuation_snapshot v
                    JOIN (
                        SELECT symbol, MAX(trade_date) AS trade_date
                        FROM stock_valuation_snapshot
                        GROUP BY symbol
                    ) latest
                      ON v.symbol = latest.symbol AND v.trade_date = latest.trade_date
                ),
                latest_balance AS (
                    SELECT b.*
                    FROM stock_balance_sheet b
                    JOIN (
                        SELECT symbol, MAX(year * 10 + quarter) AS period
                        FROM stock_balance_sheet
                        GROUP BY symbol
                    ) latest
                      ON b.symbol = latest.symbol AND b.year * 10 + b.quarter = latest.period
                ),
                latest_cashflow AS (
                    SELECT c.*
                    FROM stock_cashflow c
                    JOIN (
                        SELECT symbol, MAX(year * 10 + quarter) AS period
                        FROM stock_cashflow
                        GROUP BY symbol
                    ) latest
                      ON c.symbol = latest.symbol AND c.year * 10 + c.quarter = latest.period
                )
                SELECT
                    f.symbol,
                    COALESCE(b.name, f.symbol) AS name,
                    b.board,
                    b.industry,
                    b.status,
                    b.is_st,
                    b.list_date,
                    f.update_date,
                    f.roe_3y_avg,
                    f.roe_3y_min,
                    f.roe_latest,
                    f.pe_ttm,
                    f.pb_mrq,
                    f.ps_ttm,
                    f.pe_pct_3y,
                    f.pb_pct_3y,
                    f.ps_pct_3y,
                    f.roe_sample_years,
                    v.trade_date,
                    v.close_raw,
                    v.total_market_cap,
                    v.float_market_cap,
                    lb.liability_to_asset,
                    lc.cfo_to_np,
                    lc.cfo_to_or
                FROM stock_fundamental f
                LEFT JOIN stock_basic b ON f.symbol = b.symbol
                LEFT JOIN latest_valuation v ON f.symbol = v.symbol
                LEFT JOIN latest_balance lb ON f.symbol = lb.symbol
                LEFT JOIN latest_cashflow lc ON f.symbol = lc.symbol
                WHERE COALESCE(b.status, '1') = '1'
                  AND COALESCE(b.is_st, 0) = 0
                """,
                conn,
            )

    @staticmethod
    def _market_cap_yi(series: pd.Series) -> pd.Series:
        return series / 100_000_000

    @staticmethod
    def _fmt_table(df: pd.DataFrame, limit: int) -> str:
        if df.empty:
            return "暂无符合条件标的。"
        cols = [
            "symbol", "name", "industry", "score", "roe_3y_min", "roe_latest",
            "pe_ttm", "pb_mrq", "pe_pct_3y", "market_cap_yi", "risk_flags",
        ]
        available = [col for col in cols if col in df.columns]
        table = df.head(limit)[available].copy()
        rename = {
            "symbol": "代码",
            "name": "名称",
            "industry": "行业",
            "score": "评分",
            "roe_3y_min": "3年最低ROE",
            "roe_latest": "最新ROE",
            "pe_ttm": "PE",
            "pb_mrq": "PB",
            "pe_pct_3y": "PE三年分位",
            "market_cap_yi": "总市值(亿)",
            "risk_flags": "风险标记",
        }
        table = table.rename(columns=rename)
        formatted = table.copy()
        for col in formatted.columns:
            if pd.api.types.is_numeric_dtype(formatted[col]):
                formatted[col] = formatted[col].map(
                    lambda value: "" if pd.isna(value) else f"{value:.2f}"
                )
            else:
                formatted[col] = formatted[col].fillna("").astype(str)

        headers = list(formatted.columns)
        lines = [
            "| " + " | ".join(headers) + " |",
            "| " + " | ".join(["---"] * len(headers)) + " |",
        ]
        for row in formatted.itertuples(index=False, name=None):
            lines.append("| " + " | ".join(str(value) for value in row) + " |")
        return "\n".join(lines)

    @staticmethod
    def _risk_flags(row: pd.Series) -> str:
        flags = []
        liability_to_asset = row.get("liability_to_asset")
        cfo_to_np = row.get("cfo_to_np")
        if pd.notna(liability_to_asset) and liability_to_asset > 0.70:
            flags.append("高负债")
        if pd.notna(cfo_to_np) and cfo_to_np < 0.80:
            flags.append("现金流偏弱")
        if pd.isna(row.get("total_market_cap")):
            flags.append("缺市值")
        return "、".join(flags) if flags else "-"

    def build_pools(self) -> dict[str, pd.DataFrame]:
        df = self._load_universe()
        if df.empty:
            return {"A 白马核心": df, "B 成长趋势": df, "C 深度价值": df, "D 周期观察": df}

        numeric_cols = [
            "roe_3y_avg", "roe_3y_min", "roe_latest", "pe_ttm", "pb_mrq", "ps_ttm",
            "pe_pct_3y", "pb_pct_3y", "ps_pct_3y", "total_market_cap",
            "float_market_cap", "liability_to_asset", "cfo_to_np", "cfo_to_or",
        ]
        for col in numeric_cols:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df["market_cap_yi"] = self._market_cap_yi(df["total_market_cap"])
        df["risk_flags"] = df.apply(self._risk_flags, axis=1)

        white = df[
            (df["roe_sample_years"] >= 3)
            & (df["roe_3y_min"] >= 15)
            & (df["pe_ttm"] > 0)
            & (df["pe_pct_3y"] <= 0.45)
            & ((df["total_market_cap"].isna()) | (df["total_market_cap"] >= 30_000_000_000))
        ].copy()
        white["score"] = (
            white["roe_3y_min"].fillna(0) * 2
            + white["roe_3y_avg"].fillna(0)
            + (1 - white["pe_pct_3y"].fillna(1)) * 30
            - white["liability_to_asset"].fillna(0.4) * 10
        )

        growth = df[
            (df["roe_latest"] >= 10)
            & (df["pe_ttm"] > 0)
            & (df["pe_ttm"] <= 80)
            & (df["pb_mrq"] > 0)
            & ((df["total_market_cap"].isna()) | (df["total_market_cap"] >= 5_000_000_000))
        ].copy()
        growth["score"] = (
            growth["roe_latest"].fillna(0) * 2
            + growth["roe_3y_avg"].fillna(0)
            + (1 - growth["ps_pct_3y"].fillna(0.8)) * 20
        )

        value = df[
            (df["pe_ttm"] > 0)
            & (df["pe_ttm"] <= 12)
            & (df["pb_mrq"] > 0)
            & (df["pb_mrq"] <= 1.5)
            & (df["roe_latest"] >= 8)
        ].copy()
        value["score"] = (
            value["roe_latest"].fillna(0) * 2
            + (12 - value["pe_ttm"].fillna(12)) * 2
            + (1.5 - value["pb_mrq"].fillna(1.5)) * 10
        )

        cycle_keywords = "煤|钢|有色|化工|石油|燃气|水泥|航运|造纸|农林|牧|渔"
        cycle = df[
            df["industry"].fillna("").str.contains(cycle_keywords, regex=True)
            & (df["pb_mrq"] > 0)
            & (df["pb_mrq"] <= 2.0)
            & ((df["liability_to_asset"].isna()) | (df["liability_to_asset"] <= 0.75))
        ].copy()
        cycle["score"] = (
            cycle["roe_latest"].fillna(0)
            + (2 - cycle["pb_mrq"].fillna(2)) * 10
            + (1 - cycle["pb_pct_3y"].fillna(0.8)) * 20
        )

        pools = {
            "A 白马核心": white,
            "B 成长趋势": growth,
            "C 深度价值": value,
            "D 周期观察": cycle,
        }
        return {
            name: pool.sort_values("score", ascending=False)
            for name, pool in pools.items()
        }

    def write_report(self, output_dir: str | Path = "reports", limit: int = 30) -> Path:
        pools = self.build_pools()
        output_path = Path(output_dir) / f"midterm_pool_report_{date.today():%Y-%m-%d}.md"
        output_path.parent.mkdir(parents=True, exist_ok=True)

        lines = [
            f"# 中线四池基础选股报告（{date.today():%Y-%m-%d}）",
            "",
            "说明：A/B/C 池可作为基础候选池；D 周期池因缺商品价格、库存、产能利用率和北向/机构数据，当前仅作观察池。",
            "",
        ]
        for name, pool in pools.items():
            lines.extend([
                f"## {name}",
                "",
                f"候选数量：{len(pool)}",
                "",
                self._fmt_table(pool, limit),
                "",
            ])

        lines.extend([
            "## 数据缺口提醒",
            "",
            "- 阶段 5 的北向个股持仓、机构持仓、商品价格分位、库存和产能利用率当前没有可用数据源，报告暂不把这些条件作为硬过滤。",
            "- 市值来自不复权最新价乘最近一期总股本/流通股本；如果股本数据缺失，会保留候选但标记 `缺市值`。",
        ])
        output_path.write_text("\n".join(lines), encoding="utf-8")
        logger.info(f"中线四池报告已生成：{output_path}")
        return output_path