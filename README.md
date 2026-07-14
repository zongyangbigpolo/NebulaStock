# NebulaStock

> A 股量化选股系统：baostock 数据同步 + SQLite 本地存储 + 多策略选股 + 飞书推送。

NebulaStock 面向阿里云 ECS / Alibaba Cloud Linux 部署。系统每天收盘后同步 A 股行情和财务数据，运行内置策略，并把选股结果推送到飞书群。

## 功能概览

- 使用 baostock 拉取 A 股日 K、估值、股票基础信息、行业、季度盈利、财务质量和分红数据。
- 使用本地 SQLite 保存数据，默认路径为 `data/nebulastock_v2.db`。
- 支持全量回填、日常增量同步、缺失日线补偿、估值快照同步和中线四池报告。
- 内置短线技术策略和基础版中线 A/B/C/D 四池报告。
- 支持按策略路由到不同飞书机器人。
- 提供 Alibaba Cloud Linux 可用的运行脚本和 systemd 定时任务模板。

## 运行环境

推荐生产环境：

- Alibaba Cloud Linux 3 / 2，或其他 systemd Linux 发行版
- Python 3.10+
- Git
- 出站网络可访问 baostock 和飞书 Webhook

本项目也可以在 macOS 上开发和测试，但部署说明以阿里云 Linux 为准。

## 快速部署到 Alibaba Cloud Linux

以下示例假设项目部署在 `/opt/NebulaStock`，使用 `root` 运行。你也可以改成普通用户，但需要同步修改 systemd unit 中的路径和权限。

### 1. 安装系统依赖

Alibaba Cloud Linux 3:

```bash
sudo dnf update -y
sudo dnf install -y git curl ca-certificates gcc gcc-c++ make sqlite
```

Alibaba Cloud Linux 2:

```bash
sudo yum update -y
sudo yum install -y git curl ca-certificates gcc gcc-c++ make sqlite
```

### 2. 安装 uv 和 Python

推荐使用 uv 管理 Python 和虚拟环境：

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
source ~/.bashrc
uv python install 3.11
```

如果服务器已经有 Python 3.10+，也可以直接使用系统 Python。

### 3. 拉取代码并安装依赖

```bash
cd /opt
sudo git clone git@github.com:zongyangbigpolo/NebulaStock.git
cd /opt/NebulaStock
uv sync
chmod +x scripts/run_nebulastock.sh
```

如果服务器没有配置 GitHub SSH Key，可以改用 HTTPS：

```bash
sudo git clone https://github.com/zongyangbigpolo/NebulaStock.git
```

### 4. 配置环境变量

```bash
cd /opt/NebulaStock
cp .env.example .env
vi .env
```

必须配置：

```env
FEISHU_WEBHOOK_URL=https://open.feishu.cn/open-apis/bot/v2/hook/your-default-token
```

常用配置：

```env
DB_PATH=data/nebulastock_v2.db
START_DATE=2024-01-01
```

可选：为不同策略配置不同飞书机器人：

```env
STRATEGY_WEBHOOK_MA_VOLUME=https://open.feishu.cn/open-apis/bot/v2/hook/your-ma-volume-token
STRATEGY_WEBHOOK_TURTLE=https://open.feishu.cn/open-apis/bot/v2/hook/your-turtle-token
STRATEGY_WEBHOOK_FLAG=https://open.feishu.cn/open-apis/bot/v2/hook/your-flag-token
STRATEGY_WEBHOOK_SHAKEOUT=https://open.feishu.cn/open-apis/bot/v2/hook/your-shakeout-token
STRATEGY_WEBHOOK_LIMIT_DOWN=https://open.feishu.cn/open-apis/bot/v2/hook/your-limit-down-token
STRATEGY_WEBHOOK_RPS=https://open.feishu.cn/open-apis/bot/v2/hook/your-rps-token
```

不要把真实 `.env` 提交到 Git。

## 手动运行

所有命令都可以通过 Linux 运行脚本执行。脚本会：

- 自动切换到项目根目录
- 创建 `data/`、`reports/`、`logs/`
- 优先使用 `.venv/bin/python`
- 没有虚拟环境时 fallback 到 `uv run`
- 使用 `flock` 避免同一台机器上重复并发运行

### 首次全量回填

```bash
cd /opt/NebulaStock
./scripts/run_nebulastock.sh --backfill
```

全量回填会同步：

1. 全市场历史日 K
2. 股票基础信息和行业
3. 季度盈利数据
4. 基本面快照
5. 估值和市值快照

### 日常运行

```bash
cd /opt/NebulaStock
./scripts/run_nebulastock.sh
```

日常模式会增量同步数据、刷新基本面和估值快照、运行策略，并推送飞书。

### 常用维护命令

```bash
# 只同步股票基础信息和行业
./scripts/run_nebulastock.sh --sync-basic

# 只同步估值和市值快照
./scripts/run_nebulastock.sh --sync-valuation

# 回填季度盈利数据
./scripts/run_nebulastock.sh --backfill-profit

# 补齐有基础信息但没有日线的股票
./scripts/run_nebulastock.sh --backfill-missing-daily

# 回填资产负债、现金流和分红数据
./scripts/run_nebulastock.sh --backfill-financial-quality

# 生成中线四池 Markdown 报告
./scripts/run_nebulastock.sh --midterm-report

# 只处理指定股票
./scripts/run_nebulastock.sh --symbols 600519,000001 --sync-valuation
```

## 使用 systemd 定时运行

仓库提供了 systemd 模板：

- `deploy/systemd/nebulastock.service`
- `deploy/systemd/nebulastock.timer`

默认路径是 `/opt/NebulaStock`。如果你部署到其他目录，先修改这两个文件里的路径。

### 1. 设置服务器时区

```bash
sudo timedatectl set-timezone Asia/Shanghai
timedatectl
```

### 2. 安装 systemd unit

```bash
cd /opt/NebulaStock
sudo cp deploy/systemd/nebulastock.service /etc/systemd/system/
sudo cp deploy/systemd/nebulastock.timer /etc/systemd/system/
sudo systemctl daemon-reload
```

### 3. 启用定时任务

```bash
sudo systemctl enable --now nebulastock.timer
systemctl list-timers --all | grep nebulastock
```

默认在每周一到周五 19:15 运行，并有最多 5 分钟随机延迟，避免固定时间网络抖动。

### 4. 手动触发和查看日志

```bash
# 手动执行一次
sudo systemctl start nebulastock.service

# 查看最近日志
journalctl -u nebulastock.service -n 200 --no-pager

# 实时查看日志
journalctl -u nebulastock.service -f
```

## 内置策略

| 策略 | 说明 | Webhook key |
|---|---|---|
| MaVolume | 5 日均线上穿 20 日均线 + 放量 | `ma_volume` |
| TurtleTrade | 20 日新高突破 + 成交额过亿 + 阳线确认 | `turtle` |
| HighTightFlag | 强动量后高位窄幅整理 + 缩量 | `flag` |
| LimitUpShakeout | 昨日涨停后洗盘但支撑不破 | `shakeout` |
| UptrendLimitDown | 上升趋势中放量跌停错杀 | `limit_down` |
| RpsBreakout | RPS 相对强度突破 | `rps` |

中线报告通过 `--midterm-report` 生成，包含：

- A 白马核心
- B 成长趋势
- C 深度价值
- D 周期观察

## 数据说明

- 数据源：baostock
- 日 K 复权方式：后复权
- 市值计算：不复权最新价 × 最近一期总股本/流通股本
- 数据库：SQLite
- 默认数据库路径：`data/nebulastock_v2.db`

运行时目录：

```text
data/       SQLite 数据库，不提交 Git
reports/    中线报告，不提交 Git
logs/       预留日志目录，不提交 Git
```

## 开发和测试

```bash
uv sync --extra dev
uv run --extra dev pytest
```

可选运行 ruff：

```bash
uv run --extra dev ruff check .
```

## 常见问题

### SSH 能连上服务器，但 GitHub clone 失败

如果使用 SSH 地址 clone，需要先在 ECS 上配置 GitHub SSH Key。更简单的方式是用 HTTPS clone：

```bash
git clone https://github.com/zongyangbigpolo/NebulaStock.git
```

### `uv: command not found`

重新加载 shell 配置：

```bash
source ~/.bashrc
```

或者使用 uv 的绝对路径，通常在：

```bash
~/.local/bin/uv
```

### `FEISHU_WEBHOOK_URL` 缺失

复制并编辑 `.env`：

```bash
cp .env.example .env
vi .env
```

### systemd 没有按预期运行

依次检查：

```bash
systemctl status nebulastock.timer
systemctl status nebulastock.service
journalctl -u nebulastock.service -n 200 --no-pager
```

确认：

- `/opt/NebulaStock` 路径存在
- `.env` 已配置
- `scripts/run_nebulastock.sh` 有执行权限
- 服务器可以访问外网

### baostock 偶发超时

程序已经设置 socket 超时，并对 baostock 登录做了重试。若网络抖动导致单次任务失败，可以稍后重跑同一命令；日 K 和多数快照表使用 upsert，不会重复插入同一 `(symbol, date)` 数据。

## 许可证

MIT
