"""中线四池报告测试。"""

import pandas as pd

from nebula_stock.strategy.midterm_pool import MidtermPoolReport


def test_fmt_table_does_not_require_optional_tabulate_dependency() -> None:
    """报告表格渲染不应依赖 pandas 的 to_markdown/tabulate。"""
    df = pd.DataFrame([
        {
            "symbol": "600519",
            "name": "贵州茅台",
            "industry": "C15酒、饮料和精制茶制造业",
            "score": 125.604,
            "roe_3y_min": 34.456,
            "roe_latest": 10.571,
            "pe_ttm": 20.971,
            "pb_mrq": 6.401,
            "pe_pct_3y": 0.284,
            "market_cap_yi": 17193.543,
            "risk_flags": "-",
        }
    ])

    markdown = MidtermPoolReport._fmt_table(df, limit=5)

    assert "| 代码 | 名称 | 行业 |" in markdown
    assert "| 600519 | 贵州茅台 |" in markdown
    assert "125.60" in markdown
