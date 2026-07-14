"""NebulaStock V2 主程序入口。

两种运行模式：
  python main.py               # 日常模式：8进程增量补数据 + 跑策略 + 飞书推送（2~3分钟）
  python main.py --backfill    # 回填模式：baostock 拉全市场历史K线（首次/补数据用，约12分钟）
"""

import argparse
import sys
import os
from pathlib import Path
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent
os.chdir(PROJECT_ROOT)
load_dotenv(PROJECT_ROOT / ".env")

from datetime import date

import socket
socket.setdefaulttimeout(10.0)

from nebula_stock.core.config import get_settings
from nebula_stock.core.logger import get_logger
from nebula_stock.data.engine import DataEngine
from nebula_stock.notify.feishu import FeishuNotifier
from nebula_stock.strategy.base import BaseStrategy
from nebula_stock.strategy.high_tight_flag import HighTightFlagStrategy
from nebula_stock.strategy.limit_up_shakeout import LimitUpShakeoutStrategy
from nebula_stock.strategy.ma_volume import MaVolumeStrategy
from nebula_stock.strategy.midterm_pool import MidtermPoolReport
from nebula_stock.strategy.turtle_trade import TurtleTradeStrategy
from nebula_stock.strategy.uptrend_limit_down import UptrendLimitDownStrategy
from nebula_stock.strategy.rps_breakout import RpsBreakoutStrategy


def _parse_symbols(value: str | None) -> list[str] | None:
    if not value:
        return None
    symbols = [item.strip() for item in value.split(",") if item.strip()]
    return symbols or None


def _resolve_symbols(engine: DataEngine, requested_symbols: list[str] | None) -> list[str]:
    return requested_symbols or engine.get_local_symbols() or engine.get_all_symbols()


def _run_backfill(engine: DataEngine, logger) -> None:
    logger.info("进入回填模式...")
    all_symbols = engine.get_all_symbols()
    engine.backfill(all_symbols)
    logger.info("同步股票基础信息和行业...")
    engine.sync_stock_basic(all_symbols)
    logger.info("回填季度财务数据 (ROE / 净利率 / 毛利率)...")
    engine.backfill_profit(all_symbols)
    logger.info("聚合基本面快照（3年 ROE + PE 分位）...")
    engine.refresh_fundamental(all_symbols)
    logger.info("同步估值和市值快照...")
    engine.sync_valuation_snapshot(all_symbols)
    logger.info("NebulaStock V2 回填模式运行完成")


def _run_backfill_missing_daily(
    engine: DataEngine,
    requested_symbols: list[str] | None,
    logger,
) -> None:
    logger.info("进入缺失日线补偿模式...")
    symbols = requested_symbols or engine.get_missing_daily_symbols()
    if not symbols:
        logger.info("没有发现缺失日线的在市 A 股")
        return

    logger.info(f"准备补齐缺失日线股票：{len(symbols)} 只")
    engine.backfill(symbols)
    remaining = engine.get_missing_daily_symbols()
    logger.info(f"缺失日线补偿后仍缺失：{len(remaining)} 只")

    completed_symbols = [symbol for symbol in symbols if symbol not in set(remaining)]
    if completed_symbols:
        logger.info("同步补齐股票的季度财务、基本面和估值快照...")
        engine.backfill_profit(completed_symbols)
        engine.refresh_fundamental(completed_symbols)
        engine.sync_valuation_snapshot(completed_symbols)

    logger.info("缺失日线补偿模式运行完成")


def _run_backfill_profit(
    engine: DataEngine,
    requested_symbols: list[str] | None,
    logger,
) -> None:
    logger.info("进入财务数据回填模式...")
    symbols = _resolve_symbols(engine, requested_symbols)
    engine.backfill_profit(symbols)
    engine.refresh_fundamental(symbols)
    logger.info("财务数据回填完成")


def _run_sync_valuation(
    engine: DataEngine,
    requested_symbols: list[str] | None,
    logger,
) -> None:
    logger.info("进入估值和市值快照同步模式...")
    engine.sync_valuation_snapshot(_resolve_symbols(engine, requested_symbols))


def _run_financial_quality(
    engine: DataEngine,
    requested_symbols: list[str] | None,
    logger,
) -> None:
    logger.info("进入财务质量和分红回填模式...")
    engine.backfill_financial_quality(_resolve_symbols(engine, requested_symbols))
    logger.info("财务质量和分红回填完成")


def _run_explicit_command(args, engine: DataEngine, requested_symbols: list[str] | None, logger) -> bool:
    commands = [
        (args.backfill, lambda: _run_backfill(engine, logger)),
        (
            args.backfill_missing_daily,
            lambda: _run_backfill_missing_daily(engine, requested_symbols, logger),
        ),
        (args.backfill_profit, lambda: _run_backfill_profit(engine, requested_symbols, logger)),
        (args.sync_basic, lambda: engine.sync_stock_basic(requested_symbols)),
        (args.sync_valuation, lambda: _run_sync_valuation(engine, requested_symbols, logger)),
        (
            args.backfill_financial_quality,
            lambda: _run_financial_quality(engine, requested_symbols, logger),
        ),
        (
            args.midterm_report,
            lambda: logger.info(
                f"报告路径：{MidtermPoolReport(engine).write_report(limit=args.report_limit)}"
            ),
        ),
    ]

    for enabled, runner in commands:
        if enabled:
            runner()
            return True
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description="NebulaStock V2 选股系统")
    parser.add_argument(
        "--backfill",
        action="store_true",
        help="回填模式：通过 baostock 拉取全市场历史 K 线（约12分钟）",
    )
    parser.add_argument(
        "--backfill-profit",
        action="store_true",
        help="回填季度财务数据（ROE / 净利率 / 毛利率 / EPS 等）",
    )
    parser.add_argument(
        "--backfill-missing-daily",
        action="store_true",
        help="仅补齐 stock_basic 中在市 A 股但 stock_daily 尚无数据的股票",
    )
    parser.add_argument(
        "--sync-basic",
        action="store_true",
        help="同步股票基础信息、ST 标记、上市日期和行业映射",
    )
    parser.add_argument(
        "--sync-valuation",
        action="store_true",
        help="同步不复权最新价并生成市值快照",
    )
    parser.add_argument(
        "--backfill-financial-quality",
        action="store_true",
        help="回填资产负债率、现金流质量和分红数据",
    )
    parser.add_argument(
        "--midterm-report",
        action="store_true",
        help="生成基础版 A/B/C/D 中线四池 Markdown 报告",
    )
    parser.add_argument(
        "--symbols",
        help="仅处理指定股票，多个代码用逗号分隔，例如 600519,000001",
    )
    parser.add_argument(
        "--report-limit",
        type=int,
        default=30,
        help="中线四池报告每个池最多展示的股票数",
    )
    args = parser.parse_args()

    try:
        # 1. 初始化配置
        settings = get_settings()

        # 2. 初始化日志
        logger = get_logger(__name__)
        logger.info("NebulaStock V2 启动")

        # 3. 初始化数据引擎
        engine = DataEngine(settings)
        requested_symbols = _parse_symbols(args.symbols)

        if _run_explicit_command(args, engine, requested_symbols, logger):
            return

        # ── 日常模式：单次 API 补今天 + 策略 + 推送 ──
        logger.info("开始拉取最新快照...")
        count = engine.sync_today_bulk()
        logger.info(f"快照同步完成，写入 {count} 只股票")

        # 增量补当季财务（已入库的季度自动跳过），再刷新基本面快照
        logger.info("增量更新季度财务 + 基本面快照...")
        local_symbols = engine.get_local_symbols()
        engine.sync_stock_basic(local_symbols)
        engine.backfill_profit(local_symbols)
        engine.refresh_fundamental(local_symbols)
        engine.sync_valuation_snapshot(local_symbols)

        # 4. 策略列表（新增策略在此追加即可）
        strategies: list[BaseStrategy] = [
            MaVolumeStrategy(engine=engine, settings=settings),
            TurtleTradeStrategy(engine=engine, settings=settings),
            HighTightFlagStrategy(engine=engine, settings=settings),
            LimitUpShakeoutStrategy(engine=engine, settings=settings),
            UptrendLimitDownStrategy(engine=engine, settings=settings),
            RpsBreakoutStrategy(engine=engine, settings=settings),
        ]

        notifier = FeishuNotifier(settings)

        # 5. 遍历策略，有结果则推送至对应机器人
        for strategy in strategies:
            strategy_name = type(strategy).__name__
            logger.info(f"执行策略：{strategy_name}")

            selected: list[str] = strategy.run()
            logger.info(f"{strategy_name} 选出 {len(selected)} 只股票")

            if selected:
                notifier.send(
                    symbols=selected,
                    strategy_name=strategy_name,
                    webhook_key=strategy.webhook_key,
                )
            else:
                logger.info(f"{strategy_name} 无选股结果，跳过推送")

    except Exception:
        try:
            _logger = get_logger(__name__)
            _logger.exception("主流程发生未捕获异常，程序终止")
        except Exception:
            import traceback
            traceback.print_exc()
        sys.exit(1)

    logger.info("NebulaStock V2 运行完成")


if __name__ == "__main__":
    main()
