"""数据引擎模块：负责 SQLite 行情数据存储与 baostock 增量同步。"""

import sqlite3
from pathlib import Path
from datetime import datetime

import pandas as pd

from nebula_stock.core.config import Settings
from nebula_stock.core.logger import get_logger

logger = get_logger(__name__)


_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS stock_daily (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol   TEXT    NOT NULL,
    date     TEXT    NOT NULL,
    open     REAL,
    high     REAL,
    low      REAL,
    close    REAL,
    volume   REAL,
    turnover REAL,
    pe_ttm   REAL,
    pb_mrq   REAL,
    ps_ttm   REAL,
    UNIQUE (symbol, date)
);
"""

_CREATE_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_symbol_date ON stock_daily (symbol, date);
"""

# 季度财务数据表（ROE / 净利率 / 毛利率 / EPS 等）
_CREATE_PROFIT_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS stock_profit (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol      TEXT    NOT NULL,
    pub_date    TEXT,                -- 财报披露日
    stat_date   TEXT    NOT NULL,    -- 报告期截止日 (YYYY-MM-DD)
    year        INTEGER NOT NULL,
    quarter     INTEGER NOT NULL,    -- 1/2/3/4
    roe_avg     REAL,                -- 净资产收益率(%)
    np_margin   REAL,                -- 销售净利率(%)
    gp_margin   REAL,                -- 销售毛利率(%)
    net_profit  REAL,                -- 净利润(元)
    eps_ttm     REAL,                -- TTM 每股收益
    mb_revenue  REAL,                -- 主营营业收入(元)
    total_share REAL,                -- 总股本
    liq_share   REAL,                -- 流通股本
    UNIQUE (symbol, year, quarter)
);
"""

_CREATE_PROFIT_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_profit_symbol ON stock_profit (symbol, year DESC, quarter DESC);
"""

# 基本面快照表：每只股票一行，预聚合最近 3 年 ROE + PE 分位等
# 策略层只需 SELECT 这一张表即可做基本面过滤。
_CREATE_FUNDAMENTAL_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS stock_fundamental (
    symbol           TEXT PRIMARY KEY,
    update_date      TEXT,            -- 最近一次刷新日期
    -- 最近 3 年 ROE（年度，按"该年最后一个季度"取值。不足则 NULL）
    roe_year_1       REAL,            -- 最近一个完整年度的 ROE(%)
    roe_year_2       REAL,            -- 上一年的 ROE
    roe_year_3       REAL,            -- 再上一年的 ROE
    roe_3y_avg       REAL,            -- 三年 ROE 平均（仅在 3 年都有数据时计算）
    roe_3y_min       REAL,            -- 三年 ROE 最低
    -- 最新季度 ROE（TTM 累计口径，反映最新景气度）
    roe_latest       REAL,
    roe_latest_date  TEXT,            -- 该 ROE 对应的报告期截止日
    -- PE / PB / PS 当前值
    pe_ttm           REAL,
    pb_mrq           REAL,
    ps_ttm           REAL,
    -- 最近 3 年 PE 分位（0~1，越小越便宜）
    pe_pct_3y        REAL,
    pb_pct_3y        REAL,
    ps_pct_3y        REAL,
    -- 数据可用性（年报样本数，便于策略判断）
    roe_sample_years INTEGER,         -- 实际拿到几个年度的 ROE
    pe_sample_days   INTEGER          -- PE 分位采样天数
);
"""

_CREATE_BASIC_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS stock_basic (
    symbol               TEXT PRIMARY KEY,
    bs_code              TEXT,
    name                 TEXT,
    exchange             TEXT,
    board                TEXT,
    list_date            TEXT,
    out_date             TEXT,
    status               TEXT,
    stock_type           TEXT,
    is_st                INTEGER DEFAULT 0,
    industry             TEXT,
    industry_source      TEXT,
    industry_update_date TEXT,
    updated_at           TEXT
);
"""

_CREATE_INDUSTRY_MAP_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS stock_industry_map (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol         TEXT NOT NULL,
    source         TEXT NOT NULL,
    classification TEXT NOT NULL,
    industry_code  TEXT,
    industry_name  TEXT,
    is_primary     INTEGER DEFAULT 1,
    updated_at     TEXT,
    UNIQUE(symbol, source, classification, industry_name)
);
"""

_CREATE_VALUATION_SNAPSHOT_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS stock_valuation_snapshot (
    symbol           TEXT NOT NULL,
    trade_date       TEXT NOT NULL,
    close_raw        REAL,
    total_market_cap REAL,
    float_market_cap REAL,
    pe_ttm           REAL,
    pb_mrq           REAL,
    ps_ttm           REAL,
    turnover         REAL,
    total_share      REAL,
    liq_share        REAL,
    updated_at       TEXT,
    PRIMARY KEY(symbol, trade_date)
);
"""

_CREATE_BALANCE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS stock_balance_sheet (
    symbol             TEXT NOT NULL,
    pub_date           TEXT,
    stat_date          TEXT NOT NULL,
    year               INTEGER NOT NULL,
    quarter            INTEGER NOT NULL,
    current_ratio      REAL,
    quick_ratio        REAL,
    cash_ratio         REAL,
    yoy_liability      REAL,
    liability_to_asset REAL,
    asset_to_equity    REAL,
    UNIQUE(symbol, year, quarter)
);
"""

_CREATE_CASHFLOW_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS stock_cashflow (
    symbol                  TEXT NOT NULL,
    pub_date                TEXT,
    stat_date               TEXT NOT NULL,
    year                    INTEGER NOT NULL,
    quarter                 INTEGER NOT NULL,
    ca_to_asset             REAL,
    nca_to_asset            REAL,
    tangible_asset_to_asset REAL,
    ebit_to_interest        REAL,
    cfo_to_or               REAL,
    cfo_to_np               REAL,
    cfo_to_gr               REAL,
    UNIQUE(symbol, year, quarter)
);
"""

_CREATE_DIVIDEND_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS stock_dividend (
    id                         INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol                     TEXT NOT NULL,
    year                       INTEGER NOT NULL,
    year_type                  TEXT NOT NULL,
    divid_pre_notice_date      TEXT,
    divid_agm_pum_date         TEXT,
    divid_plan_announce_date   TEXT,
    divid_plan_date            TEXT,
    divid_regist_date          TEXT,
    divid_operate_date         TEXT,
    divid_pay_date             TEXT,
    divid_stock_market_date    TEXT,
    cash_dividend_before_tax   REAL,
    cash_dividend_after_tax    TEXT,
    stock_dividend_per_share   REAL,
    dividend_text              TEXT,
    reserve_to_stock_per_share REAL,
    UNIQUE(symbol, year, year_type, divid_plan_date, cash_dividend_before_tax)
);
"""

_CREATE_MARKET_CONTEXT_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS market_context (
    trade_date          TEXT PRIMARY KEY,
    hs300_pe           REAL,
    hs300_pe_pct_5y    REAL,
    below_pb1_ratio    REAL,
    northbound_net_buy REAL,
    source             TEXT,
    updated_at         TEXT
);
"""

_CREATE_INDUSTRY_CYCLE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS industry_cycle_context (
    industry             TEXT NOT NULL,
    date                 TEXT NOT NULL,
    commodity_name       TEXT,
    price_pct_5y         REAL,
    inventory_pct_5y     REAL,
    capacity_utilization REAL,
    source               TEXT,
    updated_at           TEXT,
    PRIMARY KEY(industry, date, commodity_name)
);
"""

# K 线 + 估值字段，传给 baostock query_history_k_data_plus
_KLINE_FIELDS = "date,open,high,low,close,volume,amount,peTTM,pbMRQ,psTTM"
# 写入 DataFrame 的列顺序（与 _KLINE_FIELDS 对齐 + symbol）
_KLINE_DB_COLS = ["symbol", "date", "open", "high", "low", "close",
                  "volume", "turnover", "pe_ttm", "pb_mrq", "ps_ttm"]
_KLINE_NUMERIC_COLS = ["open", "high", "low", "close", "volume",
                       "turnover", "pe_ttm", "pb_mrq", "ps_ttm"]
_SQLITE_TO_SQL_CHUNKSIZE = 500

_UPSERT_DAILY_SQL = """
INSERT INTO stock_daily (
    symbol, date, open, high, low, close, volume, turnover, pe_ttm, pb_mrq, ps_ttm
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(symbol, date) DO UPDATE SET
    open = excluded.open,
    high = excluded.high,
    low = excluded.low,
    close = excluded.close,
    volume = excluded.volume,
    turnover = excluded.turnover,
    pe_ttm = excluded.pe_ttm,
    pb_mrq = excluded.pb_mrq,
    ps_ttm = excluded.ps_ttm;
"""

_RAW_KLINE_FIELDS = "date,open,high,low,close,volume,amount,peTTM,pbMRQ,psTTM"


def _bs_login_with_retry(bs, attempts: int = 3, delay_seconds: int = 5):
    """baostock 登录带重试，避免长任务中偶发网络抖动直接终止阶段。"""
    import time

    last_login = None
    for attempt in range(1, attempts + 1):
        last_login = bs.login()
        if last_login.error_code == "0":
            return last_login
        logger.warning(
            f"baostock 登录失败({attempt}/{attempts}): {last_login.error_msg}"
        )
        if attempt < attempts:
            time.sleep(delay_seconds)
    return last_login


def _bs_fetch_batch(tasks: list) -> list:
    """多进程 worker：独立 login，批量拉取 baostock 数据。"""
    import baostock as bs
    lg = _bs_login_with_retry(bs)
    if lg.error_code != "0":
        return []
    results = []
    for symbol, bs_code, start, end in tasks:
        rs = bs.query_history_k_data_plus(
            bs_code,
            _KLINE_FIELDS,
            start_date=start,
            end_date=end,
            frequency="d",
            adjustflag="1",  # 后复权
        )
        if rs.error_code != "0":
            continue
        while rs.next():
            results.append([symbol] + rs.get_row_data())
    bs.logout()
    return results


class DataEngine:
    """行情数据引擎，负责 SQLite 存储和 baostock 数据同步。"""

    def __init__(self, settings: Settings) -> None:
        self.db_path: str = settings.db_path
        self.start_date: str = settings.start_date
        self._init_db()

    def _init_db(self) -> None:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(_CREATE_TABLE_SQL)
            conn.execute(_CREATE_INDEX_SQL)
            conn.execute(_CREATE_PROFIT_TABLE_SQL)
            conn.execute(_CREATE_PROFIT_INDEX_SQL)
            conn.execute(_CREATE_FUNDAMENTAL_TABLE_SQL)
            conn.execute(_CREATE_BASIC_TABLE_SQL)
            conn.execute(_CREATE_INDUSTRY_MAP_TABLE_SQL)
            conn.execute(_CREATE_VALUATION_SNAPSHOT_TABLE_SQL)
            conn.execute(_CREATE_BALANCE_TABLE_SQL)
            conn.execute(_CREATE_CASHFLOW_TABLE_SQL)
            conn.execute(_CREATE_DIVIDEND_TABLE_SQL)
            conn.execute(_CREATE_MARKET_CONTEXT_TABLE_SQL)
            conn.execute(_CREATE_INDUSTRY_CYCLE_TABLE_SQL)
            # 兼容旧库：为已存在的 stock_daily 表补充估值列
            existing_cols = {row[1] for row in conn.execute(
                "PRAGMA table_info(stock_daily)").fetchall()}
            for col in ("pe_ttm", "pb_mrq", "ps_ttm"):
                if col not in existing_cols:
                    conn.execute(f"ALTER TABLE stock_daily ADD COLUMN {col} REAL")
            conn.commit()
        logger.info(f"数据库初始化完成：{self.db_path}")

    def _get_last_date(self, symbol: str) -> str | None:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT MAX(date) FROM stock_daily WHERE symbol = ?",
                (symbol,),
            ).fetchone()
        return row[0] if row and row[0] else None

    def get_ohlcv(self, symbol: str) -> pd.DataFrame:
        with sqlite3.connect(self.db_path) as conn:
            df = pd.read_sql(
                "SELECT * FROM stock_daily WHERE symbol = ? ORDER BY date",
                conn,
                params=(symbol,),
            )
        return df

    @staticmethod
    def _to_baostock_code(symbol: str) -> str:
        """将纯数字代码转为 baostock 格式：6/9开头 -> sh，其余 -> sz。"""
        prefix = "sh" if symbol.startswith(("6", "9")) else "sz"
        return f"{prefix}.{symbol}"

    @staticmethod
    def _from_baostock_code(code: str) -> str:
        return code.split(".")[-1]

    @staticmethod
    def _board_from_symbol(symbol: str) -> str:
        if symbol.startswith("688"):
            return "科创板"
        if symbol.startswith("300"):
            return "创业板"
        if symbol.startswith(("8", "4")):
            return "北交所"
        return "主板"

    @staticmethod
    def _exchange_from_symbol(symbol: str) -> str:
        return "SH" if symbol.startswith(("6", "9")) else "SZ"

    @staticmethod
    def _to_float(value) -> float | None:
        converted = pd.to_numeric(value, errors="coerce")
        if pd.isna(converted):
            return None
        return float(converted)

    def _upsert_stock_daily(self, df: pd.DataFrame) -> int:
        """按 (symbol, date) 写入或更新日 K，避免误删同一天其他股票。"""
        if df.empty:
            return 0

        df = df[_KLINE_DB_COLS].copy()
        rows = [tuple(row) for row in df.itertuples(index=False, name=None)]
        with sqlite3.connect(self.db_path) as conn:
            conn.executemany(_UPSERT_DAILY_SQL, rows)
            conn.commit()
        return len(rows)

    def get_latest_daily_coverage(self) -> dict[str, int | str | None]:
        """返回最新交易日覆盖情况，用于发现增量同步是否只写入了部分股票。"""
        with sqlite3.connect(self.db_path) as conn:
            latest_date = conn.execute(
                "SELECT MAX(date) FROM stock_daily"
            ).fetchone()[0]
            total_symbols = conn.execute(
                "SELECT COUNT(DISTINCT symbol) FROM stock_daily"
            ).fetchone()[0]
            latest_symbols = 0
            if latest_date:
                latest_symbols = conn.execute(
                    "SELECT COUNT(DISTINCT symbol) FROM stock_daily WHERE date = ?",
                    (latest_date,),
                ).fetchone()[0]

        return {
            "latest_date": latest_date,
            "latest_symbols": latest_symbols,
            "total_symbols": total_symbols,
        }

    def get_missing_daily_symbols(self) -> list[str]:
        """返回 stock_basic 中在市 A 股但 stock_daily 尚无数据的股票代码。"""
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT symbol
                FROM stock_basic
                WHERE status = '1'
                  AND stock_type = '1'
                  AND symbol NOT IN (SELECT DISTINCT symbol FROM stock_daily)
                ORDER BY symbol
                """
            ).fetchall()
        return [row[0] for row in rows]

    def _log_latest_daily_coverage(self) -> None:
        coverage = self.get_latest_daily_coverage()
        logger.info(
            "最新交易日覆盖："
            f"{coverage['latest_date']} | "
            f"{coverage['latest_symbols']}/{coverage['total_symbols']} 只"
        )

    # ── 数据同步 ──

    def sync_today_bulk(self) -> int:
        """多进程并行通过 baostock 拉取增量数据（后复权），写入 SQLite。"""
        from datetime import date, timedelta
        from multiprocessing import Pool

        today_str = date.today().strftime("%Y-%m-%d")

        tasks = []
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT symbol, MAX(date) FROM stock_daily GROUP BY symbol"
            ).fetchall()

        if not rows:
            logger.warning("本地无股票数据，请先执行 --backfill")
            return 0

        for symbol, last_date in rows:
            if last_date and last_date >= today_str:
                continue
            start = today_str
            if last_date:
                start = (date.fromisoformat(last_date) + timedelta(days=1)).strftime("%Y-%m-%d")
            tasks.append((symbol, self._to_baostock_code(symbol), start, today_str))

        if not tasks:
            logger.info("所有股票已是最新，无需更新")
            self._log_latest_daily_coverage()
            return 0

        logger.info(f"需要更新 {len(tasks)} 只股票，启动多进程并行拉取...")

        n_workers = min(8, len(tasks))
        chunks = [tasks[i::n_workers] for i in range(n_workers)]

        with Pool(n_workers) as pool:
            batch_results = pool.map(_bs_fetch_batch, chunks)

        all_rows = []
        for batch in batch_results:
            all_rows.extend(batch)

        if not all_rows:
            logger.info("无新数据（可能非交易日）")
            self._log_latest_daily_coverage()
            return 0

        df = pd.DataFrame(
            all_rows,
            columns=["symbol", "date", "open", "high", "low", "close",
                     "volume", "turnover", "pe_ttm", "pb_mrq", "ps_ttm"],
        )
        for col in _KLINE_NUMERIC_COLS:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df = df.dropna(subset=["close"])
        df = df[df["volume"] > 0]

        count = self._upsert_stock_daily(df)

        logger.info(f"sync_today_bulk: 写入 {count} 条数据")
        self._log_latest_daily_coverage()
        return count

    def backfill(self, symbols: list[str]) -> None:
        """通过 baostock 批量回填历史日 K 线数据（后复权）。已入库的自动 skip。"""
        import baostock as bs
        from datetime import date, timedelta

        today_str = date.today().strftime("%Y-%m-%d")

        lg = _bs_login_with_retry(bs)
        if lg.error_code != "0":
            logger.error(f"baostock 登录失败: {lg.error_msg}")
            return

        success = 0
        skipped = 0
        failed = 0

        try:
            for i, symbol in enumerate(symbols):
                last_date = self._get_last_date(symbol)
                if last_date and last_date >= today_str:
                    skipped += 1
                    if (i + 1) % 500 == 0:
                        logger.info(f"已处理 {i + 1}/{len(symbols)}，成功 {success} 跳过 {skipped} 失败 {failed}")
                    continue

                start = last_date or self.start_date
                if last_date:
                    start = (date.fromisoformat(last_date) + timedelta(days=1)).strftime("%Y-%m-%d")

                bs_code = self._to_baostock_code(symbol)
                rs = bs.query_history_k_data_plus(
                    bs_code,
                    _KLINE_FIELDS,
                    start_date=start,
                    end_date=today_str,
                    frequency="d",
                    adjustflag="1",  # 后复权
                )

                if rs.error_code != "0":
                    logger.warning(f"[{symbol}] baostock 查询失败: {rs.error_msg}")
                    failed += 1
                    continue

                rows = []
                while rs.next():
                    rows.append(rs.get_row_data())

                if not rows:
                    skipped += 1
                    continue

                df = pd.DataFrame(rows, columns=rs.fields)
                df = df.rename(columns={
                    "amount": "turnover",
                    "peTTM": "pe_ttm",
                    "pbMRQ": "pb_mrq",
                    "psTTM": "ps_ttm",
                })
                for col in _KLINE_NUMERIC_COLS:
                    df[col] = pd.to_numeric(df[col], errors="coerce")
                df = df.dropna(subset=["close"])
                df = df[df["volume"] > 0]

                if df.empty:
                    skipped += 1
                    continue

                df["symbol"] = symbol
                df = df[_KLINE_DB_COLS]

                self._upsert_stock_daily(df)

                success += 1

                if (i + 1) % 500 == 0:
                    logger.info(f"已处理 {i + 1}/{len(symbols)}，成功 {success} 跳过 {skipped} 失败 {failed}")

        finally:
            bs.logout()

        logger.info(f"回填完成 — 成功: {success} | 跳过: {skipped} | 失败: {failed}")

    # ── 股票列表 ──

    def get_all_symbols(self) -> list[str]:
        """通过 baostock 获取全市场 A 股代码列表。"""
        import baostock as bs

        lg = _bs_login_with_retry(bs)
        if lg.error_code != "0":
            logger.error(f"baostock 登录失败: {lg.error_msg}")
            return []

        try:
            rs = bs.query_stock_basic(code_name="", code="")
            symbols = []
            while rs.next():
                row = rs.get_row_data()
                code = row[0]
                status = row[4]
                stock_type = row[5]
                if status == "1" and stock_type == "1":
                    symbols.append(code.split(".")[1])  # 提取纯数字代码
            logger.info(f"获取股票列表完成，共 {len(symbols)} 只")
            return symbols
        except Exception as e:
            logger.error(f"获取股票列表失败: {e}")
            return []
        finally:
            bs.logout()

    def get_local_symbols(self) -> list[str]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT DISTINCT symbol FROM stock_daily"
            ).fetchall()
        return [row[0] for row in rows]

    # ── 阶段 2：股票主数据、行业、估值快照 ──

    def _fetch_industry_by_symbol(self, bs, symbol_filter: set[str]) -> dict[str, dict]:
        industry_by_symbol: dict[str, dict] = {}
        rs_industry = bs.query_stock_industry(code="", date="")
        if rs_industry.error_code != "0":
            return industry_by_symbol

        while rs_industry.next():
            row = dict(zip(rs_industry.fields, rs_industry.get_row_data()))
            symbol = self._from_baostock_code(row.get("code", ""))
            if not symbol_filter or symbol in symbol_filter:
                industry_by_symbol[symbol] = row
        return industry_by_symbol

    def _build_basic_sync_rows(
        self,
        bs,
        industry_by_symbol: dict[str, dict],
        symbol_filter: set[str],
        now: str,
    ) -> tuple[list[tuple], list[tuple]]:
        rs_basic = bs.query_stock_basic(code="", code_name="")
        if rs_basic.error_code != "0":
            logger.error(f"股票基础信息查询失败: {rs_basic.error_msg}")
            return [], []

        basic_rows = []
        industry_rows = []
        while rs_basic.next():
            row = dict(zip(rs_basic.fields, rs_basic.get_row_data()))
            symbol = self._from_baostock_code(row.get("code", ""))
            if symbol_filter and symbol not in symbol_filter:
                continue

            basic_row, industry_row = self._build_one_basic_row(
                row, industry_by_symbol.get(symbol, {}), now
            )
            basic_rows.append(basic_row)
            if industry_row is not None:
                industry_rows.append(industry_row)
        return basic_rows, industry_rows

    def _build_one_basic_row(
        self,
        row: dict,
        industry: dict,
        now: str,
    ) -> tuple[tuple, tuple | None]:
        bs_code = row.get("code", "")
        symbol = self._from_baostock_code(bs_code)
        name = row.get("code_name") or row.get("codeName") or ""
        industry_name = industry.get("industry")
        classification = industry.get("industryClassification") or "证监会行业分类"
        basic_row = (
            symbol,
            bs_code,
            name,
            self._exchange_from_symbol(symbol),
            self._board_from_symbol(symbol),
            row.get("ipoDate"),
            row.get("outDate"),
            row.get("status"),
            row.get("type"),
            1 if "ST" in name.upper() else 0,
            industry_name,
            "CSRC" if industry_name else None,
            industry.get("updateDate"),
            now,
        )
        if not industry_name:
            return basic_row, None
        industry_row = (symbol, "BAOSTOCK", classification, None, industry_name, 1, now)
        return basic_row, industry_row

    def _write_basic_sync_rows(
        self,
        basic_rows: list[tuple],
        industry_rows: list[tuple],
    ) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.executemany(
                """
                INSERT INTO stock_basic (
                    symbol, bs_code, name, exchange, board, list_date, out_date,
                    status, stock_type, is_st, industry, industry_source,
                    industry_update_date, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    bs_code = excluded.bs_code,
                    name = excluded.name,
                    exchange = excluded.exchange,
                    board = excluded.board,
                    list_date = excluded.list_date,
                    out_date = excluded.out_date,
                    status = excluded.status,
                    stock_type = excluded.stock_type,
                    is_st = excluded.is_st,
                    industry = excluded.industry,
                    industry_source = excluded.industry_source,
                    industry_update_date = excluded.industry_update_date,
                    updated_at = excluded.updated_at;
                """,
                basic_rows,
            )
            conn.executemany(
                """
                INSERT INTO stock_industry_map (
                    symbol, source, classification, industry_code,
                    industry_name, is_primary, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, source, classification, industry_name) DO UPDATE SET
                    is_primary = excluded.is_primary,
                    updated_at = excluded.updated_at;
                """,
                industry_rows,
            )
            conn.commit()

    def sync_stock_basic(self, symbols: list[str] | None = None) -> int:
        """同步股票主数据和 baostock 证监会行业分类。"""
        import baostock as bs

        symbol_filter = set(symbols or [])
        now = datetime.now().isoformat(timespec="seconds")

        lg = _bs_login_with_retry(bs)
        if lg.error_code != "0":
            logger.error(f"baostock 登录失败: {lg.error_msg}")
            return 0

        try:
            industry_by_symbol = self._fetch_industry_by_symbol(bs, symbol_filter)
            basic_rows, industry_rows = self._build_basic_sync_rows(
                bs, industry_by_symbol, symbol_filter, now
            )
            self._write_basic_sync_rows(basic_rows, industry_rows)

            logger.info(
                f"股票主数据同步完成：{len(basic_rows)} 只，行业映射 {len(industry_rows)} 条"
            )
            return len(basic_rows)
        finally:
            bs.logout()

    def _latest_share_by_symbol(self) -> dict[str, tuple[float | None, float | None]]:
        with sqlite3.connect(self.db_path) as conn:
            share_rows = conn.execute(
                """
                SELECT p.symbol, p.total_share, p.liq_share
                FROM stock_profit p
                JOIN (
                    SELECT symbol, MAX(year * 10 + quarter) AS max_period
                    FROM stock_profit GROUP BY symbol
                ) latest
                  ON p.symbol = latest.symbol
                 AND p.year * 10 + p.quarter = latest.max_period
                """
            ).fetchall()
        return {row[0]: (row[1], row[2]) for row in share_rows}

    def _fetch_latest_raw_kline(self, bs, symbol: str, start: str, end: str) -> dict | None:
        rs = bs.query_history_k_data_plus(
            self._to_baostock_code(symbol),
            _RAW_KLINE_FIELDS,
            start_date=start,
            end_date=end,
            frequency="d",
            adjustflag="3",
        )
        if rs.error_code != "0":
            return None

        raw_rows = []
        while rs.next():
            raw_rows.append(dict(zip(rs.fields, rs.get_row_data())))
        return raw_rows[-1] if raw_rows else None

    def _build_valuation_row(
        self,
        symbol: str,
        latest: dict,
        share_by_symbol: dict[str, tuple[float | None, float | None]],
        now: str,
    ) -> tuple:
        close_raw = self._to_float(latest.get("close"))
        total_share, liq_share = share_by_symbol.get(symbol, (None, None))
        total_market_cap = close_raw * total_share if close_raw and total_share else None
        float_market_cap = close_raw * liq_share if close_raw and liq_share else None
        return (
            symbol,
            latest.get("date"),
            close_raw,
            total_market_cap,
            float_market_cap,
            self._to_float(latest.get("peTTM")),
            self._to_float(latest.get("pbMRQ")),
            self._to_float(latest.get("psTTM")),
            self._to_float(latest.get("amount")),
            self._to_float(total_share),
            self._to_float(liq_share),
            now,
        )

    def _write_valuation_rows(self, rows: list[tuple]) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.executemany(
                """
                INSERT INTO stock_valuation_snapshot (
                    symbol, trade_date, close_raw, total_market_cap, float_market_cap,
                    pe_ttm, pb_mrq, ps_ttm, turnover, total_share, liq_share, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, trade_date) DO UPDATE SET
                    close_raw = excluded.close_raw,
                    total_market_cap = excluded.total_market_cap,
                    float_market_cap = excluded.float_market_cap,
                    pe_ttm = excluded.pe_ttm,
                    pb_mrq = excluded.pb_mrq,
                    ps_ttm = excluded.ps_ttm,
                    turnover = excluded.turnover,
                    total_share = excluded.total_share,
                    liq_share = excluded.liq_share,
                    updated_at = excluded.updated_at;
                """,
                rows,
            )
            conn.commit()

    def sync_valuation_snapshot(self, symbols: list[str] | None = None) -> int:
        """同步不复权最新价并计算总市值/流通市值快照。"""
        import baostock as bs
        from datetime import date, timedelta

        symbols = symbols or self.get_local_symbols()
        if not symbols:
            logger.warning("无股票代码，跳过估值快照同步")
            return 0

        today = date.today()
        start = (today - timedelta(days=15)).strftime("%Y-%m-%d")
        end = today.strftime("%Y-%m-%d")
        now = datetime.now().isoformat(timespec="seconds")

        lg = _bs_login_with_retry(bs)
        if lg.error_code != "0":
            logger.error(f"baostock 登录失败: {lg.error_msg}")
            return 0

        rows = []
        try:
            share_by_symbol = self._latest_share_by_symbol()
            for symbol in symbols:
                latest = self._fetch_latest_raw_kline(bs, symbol, start, end)
                if latest is None:
                    continue
                rows.append(self._build_valuation_row(symbol, latest, share_by_symbol, now))
        finally:
            bs.logout()

        if not rows:
            logger.warning("估值快照无可写入数据")
            return 0

        self._write_valuation_rows(rows)

        logger.info(f"估值快照同步完成：{len(rows)} 只")
        return len(rows)

    # ── 阶段 4：财务质量和分红原料 ──

    def _financial_quality_years(self) -> list[int]:
        years = sorted({year for year, _quarter in self._quarters_to_fetch("__dummy__")})
        if years:
            return years
        from datetime import date
        return list(range(int(self.start_date[:4]), date.today().year + 1))

    def _fetch_balance_rows_for_symbol(self, bs, symbol: str, bs_code: str, year: int) -> list[tuple]:
        rows = []
        for quarter in range(1, 5):
            rs_balance = bs.query_balance_data(code=bs_code, year=year, quarter=quarter)
            if rs_balance.error_code != "0":
                continue
            while rs_balance.next():
                row = rs_balance.get_row_data()
                rows.append((
                    symbol, row[1], row[2], year, quarter,
                    self._to_float(row[3]), self._to_float(row[4]),
                    self._to_float(row[5]), self._to_float(row[6]),
                    self._to_float(row[7]), self._to_float(row[8]),
                ))
        return rows

    def _fetch_cashflow_rows_for_symbol(self, bs, symbol: str, bs_code: str, year: int) -> list[tuple]:
        rows = []
        for quarter in range(1, 5):
            rs_cash = bs.query_cash_flow_data(code=bs_code, year=year, quarter=quarter)
            if rs_cash.error_code != "0":
                continue
            while rs_cash.next():
                row = rs_cash.get_row_data()
                rows.append((
                    symbol, row[1], row[2], year, quarter,
                    self._to_float(row[3]), self._to_float(row[4]),
                    self._to_float(row[5]), self._to_float(row[6]),
                    self._to_float(row[7]), self._to_float(row[8]),
                    self._to_float(row[9]),
                ))
        return rows

    def _fetch_dividend_rows_for_symbol(self, bs, symbol: str, bs_code: str, year: int) -> list[tuple]:
        rows = []
        rs_dividend = bs.query_dividend_data(code=bs_code, year=year, yearType="report")
        if rs_dividend.error_code != "0":
            return rows
        while rs_dividend.next():
            row = rs_dividend.get_row_data()
            rows.append((
                symbol, year, "report", row[1], row[2], row[3], row[4],
                row[5], row[6], row[7], row[8], self._to_float(row[9]),
                row[10], self._to_float(row[11]), row[12], self._to_float(row[13]),
            ))
        return rows

    def _fetch_financial_quality_rows(self, bs, symbols: list[str]) -> tuple[list, list, list]:
        balance_rows = []
        cashflow_rows = []
        dividend_rows = []
        years = self._financial_quality_years()

        for index, symbol in enumerate(symbols, start=1):
            bs_code = self._to_baostock_code(symbol)
            for year in years:
                balance_rows.extend(self._fetch_balance_rows_for_symbol(bs, symbol, bs_code, year))
                cashflow_rows.extend(self._fetch_cashflow_rows_for_symbol(bs, symbol, bs_code, year))
                dividend_rows.extend(self._fetch_dividend_rows_for_symbol(bs, symbol, bs_code, year))

            if index % 100 == 0:
                logger.info(f"财务质量已处理 {index}/{len(symbols)}")

        return balance_rows, cashflow_rows, dividend_rows

    def _write_financial_quality_rows(
        self,
        balance_rows: list[tuple],
        cashflow_rows: list[tuple],
        dividend_rows: list[tuple],
    ) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.executemany(
                """
                INSERT INTO stock_balance_sheet (
                    symbol, pub_date, stat_date, year, quarter, current_ratio,
                    quick_ratio, cash_ratio, yoy_liability, liability_to_asset,
                    asset_to_equity
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, year, quarter) DO UPDATE SET
                    pub_date = excluded.pub_date,
                    stat_date = excluded.stat_date,
                    current_ratio = excluded.current_ratio,
                    quick_ratio = excluded.quick_ratio,
                    cash_ratio = excluded.cash_ratio,
                    yoy_liability = excluded.yoy_liability,
                    liability_to_asset = excluded.liability_to_asset,
                    asset_to_equity = excluded.asset_to_equity;
                """,
                balance_rows,
            )
            conn.executemany(
                """
                INSERT INTO stock_cashflow (
                    symbol, pub_date, stat_date, year, quarter, ca_to_asset,
                    nca_to_asset, tangible_asset_to_asset, ebit_to_interest,
                    cfo_to_or, cfo_to_np, cfo_to_gr
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, year, quarter) DO UPDATE SET
                    pub_date = excluded.pub_date,
                    stat_date = excluded.stat_date,
                    ca_to_asset = excluded.ca_to_asset,
                    nca_to_asset = excluded.nca_to_asset,
                    tangible_asset_to_asset = excluded.tangible_asset_to_asset,
                    ebit_to_interest = excluded.ebit_to_interest,
                    cfo_to_or = excluded.cfo_to_or,
                    cfo_to_np = excluded.cfo_to_np,
                    cfo_to_gr = excluded.cfo_to_gr;
                """,
                cashflow_rows,
            )
            conn.executemany(
                """
                INSERT OR IGNORE INTO stock_dividend (
                    symbol, year, year_type, divid_pre_notice_date, divid_agm_pum_date,
                    divid_plan_announce_date, divid_plan_date, divid_regist_date,
                    divid_operate_date, divid_pay_date, divid_stock_market_date,
                    cash_dividend_before_tax, cash_dividend_after_tax,
                    stock_dividend_per_share, dividend_text, reserve_to_stock_per_share
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                dividend_rows,
            )
            conn.commit()

    def backfill_financial_quality(self, symbols: list[str]) -> int:
        """同步资产负债率、现金流质量、分红等 baostock 可用财务质量指标。"""
        import baostock as bs

        lg = _bs_login_with_retry(bs)
        if lg.error_code != "0":
            logger.error(f"baostock 登录失败: {lg.error_msg}")
            return 0

        try:
            balance_rows, cashflow_rows, dividend_rows = self._fetch_financial_quality_rows(
                bs, symbols
            )
        finally:
            bs.logout()

        self._write_financial_quality_rows(balance_rows, cashflow_rows, dividend_rows)

        logger.info(
            "财务质量同步完成："
            f"资产负债 {len(balance_rows)} 条，现金流 {len(cashflow_rows)} 条，"
            f"分红 {len(dividend_rows)} 条"
        )
        return len(balance_rows) + len(cashflow_rows) + len(dividend_rows)

    # ── 季度财务数据 (ROE / 净利率 / 毛利率 / EPS) ──

    def _quarters_to_fetch(self, symbol: str) -> list[tuple[int, int]]:
        """根据 start_date 至今，列出需要拉取且尚未入库的 (year, quarter)。"""
        from datetime import date

        start_year = int(self.start_date.split("-")[0])
        today = date.today()

        # 按当前自然日推算最近一个"理论上已披露"的季度
        # （财报披露有滞后，这里粗略按月份切分，已存在则跳过即可）
        all_quarters: list[tuple[int, int]] = []
        for y in range(start_year, today.year + 1):
            for q in range(1, 5):
                # 不超过当前时间所在的季度
                if y == today.year and q > (today.month - 1) // 3 + 1:
                    break
                all_quarters.append((y, q))

        with sqlite3.connect(self.db_path) as conn:
            existing = conn.execute(
                "SELECT year, quarter FROM stock_profit WHERE symbol = ?",
                (symbol,),
            ).fetchall()
        existing_set = {(int(y), int(q)) for y, q in existing}

        return [yq for yq in all_quarters if yq not in existing_set]

    def backfill_profit(self, symbols: list[str]) -> None:
        """通过 baostock 拉取 ROE/净利率/毛利率/EPS 等季度数据，入库 stock_profit。"""
        import baostock as bs

        lg = _bs_login_with_retry(bs)
        if lg.error_code != "0":
            logger.error(f"baostock 登录失败: {lg.error_msg}")
            return

        success = 0
        skipped = 0
        failed = 0

        try:
            for i, symbol in enumerate(symbols):
                quarters = self._quarters_to_fetch(symbol)
                if not quarters:
                    skipped += 1
                    continue

                bs_code = self._to_baostock_code(symbol)
                rows_to_insert = []

                for year, quarter in quarters:
                    rs = bs.query_profit_data(code=bs_code, year=year, quarter=quarter)
                    if rs.error_code != "0":
                        continue
                    while rs.next():
                        row = rs.get_row_data()
                        # baostock 返回字段: code, pubDate, statDate, roeAvg,
                        #   npMargin, gpMargin, netProfit, epsTTM, MBRevenue,
                        #   totalShare, liqaShare
                        roe_avg = pd.to_numeric(row[3], errors="coerce")
                        np_margin = pd.to_numeric(row[4], errors="coerce")
                        gp_margin = pd.to_numeric(row[5], errors="coerce")
                        rows_to_insert.append({
                            "symbol":      symbol,
                            "pub_date":    row[1],
                            "stat_date":   row[2],
                            "year":        year,
                            "quarter":     quarter,
                            "roe_avg":     roe_avg * 100,
                            "np_margin":   np_margin * 100,
                            "gp_margin":   gp_margin * 100,
                            "net_profit":  pd.to_numeric(row[6], errors="coerce"),
                            "eps_ttm":     pd.to_numeric(row[7], errors="coerce"),
                            "mb_revenue":  pd.to_numeric(row[8], errors="coerce"),
                            "total_share": pd.to_numeric(row[9], errors="coerce"),
                            "liq_share":   pd.to_numeric(row[10], errors="coerce"),
                        })

                if not rows_to_insert:
                    skipped += 1
                    continue

                df = pd.DataFrame(rows_to_insert)
                try:
                    with sqlite3.connect(self.db_path) as conn:
                        df.to_sql(
                            "stock_profit",
                            conn,
                            if_exists="append",
                            index=False,
                            method="multi",
                            chunksize=_SQLITE_TO_SQL_CHUNKSIZE,
                        )
                except sqlite3.IntegrityError:
                    pass

                success += 1

                if (i + 1) % 200 == 0:
                    logger.info(f"profit 已处理 {i + 1}/{len(symbols)}，"
                                f"成功 {success} 跳过 {skipped} 失败 {failed}")
        finally:
            bs.logout()

        logger.info(f"profit 回填完成 — 成功: {success} | 跳过: {skipped} | 失败: {failed}")

    def get_profit(self, symbol: str) -> pd.DataFrame:
        """读取某只股票的全部季度财务数据，按时间正序。"""
        with sqlite3.connect(self.db_path) as conn:
            df = pd.read_sql(
                "SELECT * FROM stock_profit WHERE symbol = ? "
                "ORDER BY year, quarter",
                conn,
                params=(symbol,),
            )
        return df

    # ── 基本面快照（预聚合：3年 ROE + PE 分位） ──

    @staticmethod
    def _compute_fundamental_row(
        symbol: str,
        kline_df: pd.DataFrame,
        profit_df: pd.DataFrame,
    ) -> dict | None:
        """根据 K 线 + 季度财务原料，计算单只股票的基本面快照行。"""
        if kline_df.empty:
            return None

        kline_df = kline_df.sort_values("date")
        last_row = kline_df.iloc[-1]
        update_date = last_row["date"]

        # —— PE / PB / PS 当前值 ——
        pe_now = pd.to_numeric(last_row.get("pe_ttm"), errors="coerce")
        pb_now = pd.to_numeric(last_row.get("pb_mrq"), errors="coerce")
        ps_now = pd.to_numeric(last_row.get("ps_ttm"), errors="coerce")

        # —— 最近 3 年 PE/PB/PS 分位（基于最近 ~756 个交易日） ——
        cutoff = (pd.to_datetime(update_date) - pd.DateOffset(years=3)).strftime("%Y-%m-%d")
        recent3y = kline_df[kline_df["date"] >= cutoff].copy()
        for col in ("pe_ttm", "pb_mrq", "ps_ttm"):
            recent3y[col] = pd.to_numeric(recent3y[col], errors="coerce")

        def _pct(series: pd.Series, current: float) -> float | None:
            s = series.dropna()
            # 剔除负值（亏损时 PE 无意义）
            s = s[s > 0]
            if len(s) < 60 or pd.isna(current) or current <= 0:
                return None
            return float((s < current).mean())

        pe_pct_3y = _pct(recent3y["pe_ttm"], pe_now)
        pb_pct_3y = _pct(recent3y["pb_mrq"], pb_now)
        ps_pct_3y = _pct(recent3y["ps_ttm"], ps_now)
        pe_sample = int(recent3y["pe_ttm"].dropna().shape[0])

        # —— ROE：取最近 3 个完整年度 + 最新季度 ROE ——
        roe_year_1 = roe_year_2 = roe_year_3 = None
        roe_3y_avg = roe_3y_min = None
        roe_latest = None
        roe_latest_date = None
        roe_sample_years = 0

        if not profit_df.empty:
            pf = profit_df.copy()
            pf["roe_avg"] = pd.to_numeric(pf["roe_avg"], errors="coerce")
            pf = pf.dropna(subset=["roe_avg"])
            pf = pf.sort_values(["year", "quarter"])

            # 最新一期 ROE（不限季度，反映最新景气）
            if not pf.empty:
                latest = pf.iloc[-1]
                roe_latest = float(latest["roe_avg"])
                roe_latest_date = latest["stat_date"]

            # 各年度的 ROE：取该年度最大季度（年报优先 / 否则最新季度）的 roe_avg
            yearly = (
                pf.sort_values(["year", "quarter"])
                  .groupby("year", as_index=False)
                  .last()[["year", "quarter", "roe_avg"]]
            )
            # 仅取"完整年度"——quarter==4 视为完整年报
            yearly_full = yearly[yearly["quarter"] == 4]
            yearly_full = yearly_full.sort_values("year", ascending=False)

            roe_list = yearly_full["roe_avg"].tolist()
            if len(roe_list) >= 1:
                roe_year_1 = float(roe_list[0])
            if len(roe_list) >= 2:
                roe_year_2 = float(roe_list[1])
            if len(roe_list) >= 3:
                roe_year_3 = float(roe_list[2])
            roe_sample_years = min(3, len(roe_list))

            # 仅在 3 年都有时计算均值/最低
            if roe_sample_years >= 3:
                three = [roe_year_1, roe_year_2, roe_year_3]
                roe_3y_avg = float(sum(three) / 3)
                roe_3y_min = float(min(three))

        return {
            "symbol":           symbol,
            "update_date":      update_date,
            "roe_year_1":       roe_year_1,
            "roe_year_2":       roe_year_2,
            "roe_year_3":       roe_year_3,
            "roe_3y_avg":       roe_3y_avg,
            "roe_3y_min":       roe_3y_min,
            "roe_latest":       roe_latest,
            "roe_latest_date":  roe_latest_date,
            "pe_ttm":           None if pd.isna(pe_now) else float(pe_now),
            "pb_mrq":           None if pd.isna(pb_now) else float(pb_now),
            "ps_ttm":           None if pd.isna(ps_now) else float(ps_now),
            "pe_pct_3y":        pe_pct_3y,
            "pb_pct_3y":        pb_pct_3y,
            "ps_pct_3y":        ps_pct_3y,
            "roe_sample_years": roe_sample_years,
            "pe_sample_days":   pe_sample,
        }

    def refresh_fundamental(self, symbols: list[str] | None = None) -> int:
        """重算并 upsert 基本面快照表。可在每次 backfill / 日常同步后调用。

        Args:
            symbols: 指定股票列表；None 表示对所有本地股票全量刷新。

        Returns:
            实际刷新的股票数量。
        """
        if symbols is None:
            symbols = self.get_local_symbols()

        if not symbols:
            logger.warning("无本地股票，跳过 fundamental 刷新")
            return 0

        rows: list[dict] = []
        with sqlite3.connect(self.db_path) as conn:
            for symbol in symbols:
                kline = pd.read_sql(
                    "SELECT date, pe_ttm, pb_mrq, ps_ttm FROM stock_daily "
                    "WHERE symbol = ? ORDER BY date",
                    conn, params=(symbol,),
                )
                profit = pd.read_sql(
                    "SELECT * FROM stock_profit WHERE symbol = ? "
                    "ORDER BY year, quarter",
                    conn, params=(symbol,),
                )
                row = self._compute_fundamental_row(symbol, kline, profit)
                if row is not None:
                    rows.append(row)

        if not rows:
            return 0

        df = pd.DataFrame(rows)
        with sqlite3.connect(self.db_path) as conn:
            # upsert：先删后插
            symbols_to_delete = [r["symbol"] for r in rows]
            for i in range(0, len(symbols_to_delete), _SQLITE_TO_SQL_CHUNKSIZE):
                chunk = symbols_to_delete[i:i + _SQLITE_TO_SQL_CHUNKSIZE]
                placeholders = ",".join("?" * len(chunk))
                conn.execute(
                    f"DELETE FROM stock_fundamental WHERE symbol IN ({placeholders})",
                    chunk,
                )
            df.to_sql(
                "stock_fundamental",
                conn,
                if_exists="append",
                index=False,
                method="multi",
                chunksize=_SQLITE_TO_SQL_CHUNKSIZE,
            )
            conn.commit()

        logger.info(f"fundamental 刷新完成：{len(rows)} 只股票")
        return len(rows)

    def get_fundamental(self, symbol: str) -> dict | None:
        """读取单只股票的基本面快照。"""
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM stock_fundamental WHERE symbol = ?",
                (symbol,),
            ).fetchone()
            if not row:
                return None
            cols = [c[0] for c in conn.execute(
                "SELECT * FROM stock_fundamental LIMIT 0").description]
        return dict(zip(cols, row))

    def query_fundamental(self, where: str = "1=1") -> pd.DataFrame:
        """按自定义 SQL 条件批量查询基本面，便于策略筛选。

        Example:
            engine.query_fundamental(
                "roe_3y_min > 15 AND pe_pct_3y < 0.3 AND pe_ttm > 0"
            )
        """
        with sqlite3.connect(self.db_path) as conn:
            return pd.read_sql(
                f"SELECT * FROM stock_fundamental WHERE {where}", conn
            )
