# SmartMoney 长期采集部署计划

## 1. 目标与结论

目标不是立刻建设交易系统，而是连续、可审计地积累 Smart Money、价格和实验性 OI 数据，用于验证指标与未来价格走势是否存在稳定关联。

推荐方案：

- 使用一台独立 Linux 云主机持续运行 `smart_signal.scheduler`。
- 起步规格为 `2 vCPU / 2 GB RAM / 40 GB+ SSD`，Ubuntu 24.04 LTS 或 Debian 12。
- 先按小时购买候选区域，完成 72 小时连通性试运行；通过后再考虑月付或长期承诺。
- SQLite 继续作为主存储，放在云主机本地 SSD；现阶段不引入 PostgreSQL。
- 每小时做 SQLite 一致性备份并上传对象存储，每天保留云主机快照。
- Dashboard 只监听 `127.0.0.1`，通过 SSH 隧道或 Tailscale 私网访问，不开放公共端口。

AWS Lightsail 可作为容易维护的首选参考。其当前含公网 IPv4 的 `2 vCPU / 2 GB / 60 GB` Linux 套餐为每月 12 美元，并支持按小时计费上限；这足以承载当前约 63 秒完成一次全市场采集的负载。官方资料：

- [Lightsail Linux 套餐](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-bundles.html)
- [Lightsail 自动快照](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-faq-snapshots.html)

云厂商不是关键约束。真正的选择标准是该区域能否持续访问 Binance 页面内部接口和 Futures WebSocket，并符合当地法律、平台条款及账户要求。

## 2. 区域选择与 72 小时预检

不要直接购买年付机器。先分别测试一个或两个允许访问 `binance.com` 的候选区域，优先选择距离较近的亚太区域，但不预设某个区域一定可用。

候选机创建后检查：

```bash
curl -fsS --max-time 10 \
  'https://www.binance.com/bapi/futures/v1/public/future/smart-money/signal/overview?symbol=BTCUSDT'

curl -fsS --max-time 10 \
  'https://fapi.binance.com/fapi/v1/openInterest?symbol=BTCUSDT'
```

然后运行项目的 20 交易对 smoke test 和一次全市场采集。候选区域必须满足：

- overview API 连续 100 次请求无 DNS、TLS、403、451 或区域重定向错误。
- Futures WebSocket 连续运行 24 小时，自动重连后能继续刷新价格。
- 连续 72 小时内每轮 `completed_symbol_count = 541`。
- 有数据交易对不存在 transport timeout；`success: true, data: null` 单独视为上游无覆盖。
- 每轮全市场采集 P95 小于 120 秒，不能接近 5 分钟调度周期。

任何区域不满足以上条件就删除实例并换区域，不通过代理掩盖不稳定或不合规的网络环境。

## 3. 首次部署步骤

### 3.1 创建专用用户和目录

```bash
sudo useradd --system --create-home --shell /bin/bash smartmoney
sudo mkdir -p /opt/smartmoney
sudo chown smartmoney:smartmoney /opt/smartmoney
```

仅开放 SSH。云防火墙和系统防火墙都不要开放 `8765`。

### 3.2 安装项目

```bash
sudo -u smartmoney git clone https://github.com/y18929284608-byte/BNSmartMoneyMonitor.git /opt/smartmoney
cd /opt/smartmoney
sudo -u smartmoney python3.11 -m venv .venv
sudo -u smartmoney .venv/bin/pip install -r requirements.txt
sudo -u smartmoney .venv/bin/playwright install chromium
sudo .venv/bin/playwright install-deps chromium
sudo -u smartmoney mkdir -p .tmp data logs pw-profile
```

如果 Binance Smart Money 页面以后要求登录，只在服务器上执行一次 `smart_signal.bootstrap_login`，并保护 `pw-profile/`。该目录可能包含 cookies，禁止上传 GitHub 或备份到未加密的公共位置。

### 3.3 分级验证

先测试固定交易对：

```bash
sudo -u smartmoney env TMPDIR=/opt/smartmoney/.tmp PYTHONPATH=/opt/smartmoney/src \
  /opt/smartmoney/.venv/bin/python -m smart_signal.collector \
  --symbols BTCUSDT,ETHUSDT,BNBUSDT,SOLUSDT,XRPUSDT \
  --headless
```

通过后运行一次全市场：

```bash
sudo -u smartmoney env TMPDIR=/opt/smartmoney/.tmp PYTHONPATH=/opt/smartmoney/src \
  /opt/smartmoney/.venv/bin/python -m smart_signal.collector --headless
```

验收数据库：

```bash
sqlite3 /opt/smartmoney/data/smart_signal.sqlite3 \
  'SELECT status,target_symbol_count,completed_symbol_count,successful_symbol_count,failed_symbol_count,rows_written FROM collection_run ORDER BY started_at_utc DESC LIMIT 1;'
```

### 3.4 启用 systemd

复制 `deploy/systemd/smartmoney.service` 到 `/etc/systemd/system/`，把 `User=CHANGE_ME` 改为 `User=smartmoney`：

```bash
sudo cp deploy/systemd/smartmoney.service /etc/systemd/system/smartmoney.service
sudo sed -i 's/User=CHANGE_ME/User=smartmoney/' /etc/systemd/system/smartmoney.service
sudo systemctl daemon-reload
sudo systemctl enable --now smartmoney.service
sudo systemctl status smartmoney.service
```

查看日志：

```bash
sudo journalctl -u smartmoney.service -f
```

## 4. Dashboard 私有访问

最简单方案是 SSH 端口转发：

```bash
ssh -L 8765:127.0.0.1:8765 smartmoney-server
```

随后访问 `http://127.0.0.1:8765`。

需要手机或多台电脑访问时，可使用 Tailscale 私网，但 Dashboard 仍不应直接暴露公网。Tailscale 支持在私有 tailnet 内访问和分享机器服务：[Tailscale 服务访问文档](https://tailscale.com/kb/1354/share)。

## 5. 数据备份与恢复

### 5.1 备份原则

- 不要在数据库写入时直接 `cp data/smart_signal.sqlite3`。
- 使用 SQLite `.backup` API 生成一致性副本。
- 每小时上传一个压缩、加密后的数据库副本到对象存储。
- 建议保留 `48` 个小时备份、`30` 个日备份和 `12` 个月备份。
- 每天启用一份云主机自动快照。Lightsail 自动快照保留最近 7 份；重要节点另存手动快照。
- 每月实际执行一次恢复演练，而不是只检查备份文件是否存在。

示例一致性备份：

```bash
mkdir -p /opt/smartmoney/backups
sqlite3 /opt/smartmoney/data/smart_signal.sqlite3 \
  ".backup '/opt/smartmoney/backups/smart_signal.sqlite3'"
gzip -f /opt/smartmoney/backups/smart_signal.sqlite3
```

对象存储凭证只能放在权限为 `0600` 的系统配置或云实例角色中，禁止放入仓库。未来的 Coinglass 等 API key 同样只能通过环境变量或 secret manager 注入。

### 5.2 恢复目标

- RPO：最多丢失 1 小时数据。
- RTO：4 小时内在新实例恢复 scheduler、SQLite 和 Dashboard。
- 恢复后首先检查最近一次 `collection_run`，再恢复调度，避免重复运行无法审计。

## 6. 监控与告警

每 5 分钟检查一次，连续两次异常再告警：

- `smartmoney.service` 必须为 active。
- 最近一次 `collection_run.started_at_utc` 距当前不超过 10 分钟。
- 最近完成轮次 `completed_symbol_count` 必须等于目标交易对数。
- transport/network 失败数必须为 0；上游 `data:null` 数量单独记录趋势。
- `futures_price_snapshot.json` 更新时间不超过 60 秒。
- SQLite `PRAGMA integrity_check` 每日返回 `ok`。
- 磁盘使用率低于 70%，数据库和日志增长速度无异常。
- 每轮采集 P95 小于 120 秒。

建议先输出一个本机健康检查脚本，再接入 Healthchecks.io、Uptime Kuma 或云厂商告警。监控只上报状态和计数，不上传原始持仓数据、cookies 或密钥。

## 7. 长期研究数据要求

### 7.1 最短观察期

- 72 小时：验证部署和网络，不评价策略。
- 2 周：检查缺失率、时间错位、交易对覆盖变化和数据源稳定性。
- 8 至 12 周：第一轮统计研究；需覆盖不同波动阶段。
- 3 至 6 个月：才适合评价因子稳定性和市场状态依赖。

### 7.2 研究前的数据质量门槛

- 5 分钟桶完整率至少 99%。
- Smart Money 与价格必须使用实际采集时间对齐，不能仅按运行开始时间假设同步。
- 只使用信号产生后可获得的价格计算未来收益，避免未来数据泄漏。
- 对 Binance `data:null`、新上市、下架和更名交易对建立显式样本状态。
- 回测必须计入手续费、滑点、资金费率以及多重检验偏差。

### 7.3 第一阶段研究输出

按交易对和时间构建：

- Smart Money 持仓量、账户数、多空比及其变化率。
- 同期价格、未来 `5m / 30m / 1h / 4h / 24h` 收益。
- 波动率、成交额、市场方向和资金费率等控制变量。
- 信号分位数组合、横截面 IC、方向命中率、换手率和最大回撤。
- 按牛市、熊市、高波动和低波动状态分层的稳定性结果。

只有在样本外仍稳定、扣除成本后仍有优势时，才进入告警或模拟交易阶段。当前项目仍是数据观察和因子验证系统，不应自动下单。

## 8. 分阶段执行清单

### Phase A：云端试运行（1 至 3 天）

- 创建按小时计费的候选实例。
- 完成 REST、WebSocket、Playwright 和全市场预检。
- 连续运行 72 小时，记录每轮耗时与错误类型。

### Phase B：长期采集基础设施（第 1 周）

- 固定通过预检的区域。
- 配置 systemd、小时备份、每日快照、私有 Dashboard 和异常告警。
- 完成一次从对象存储恢复数据库的演练。

### Phase C：数据质量观察（第 2 至 4 周）

- 生成每日质量报告。
- 修复时间错位、缺失桶、交易对变化和价格覆盖问题。
- 冻结第一版研究数据字典。

### Phase D：因子验证（第 2 至 6 个月）

- 预先定义假设和指标，避免看到结果后反复调整阈值。
- 做训练期、验证期和最终样本外测试。
- 记录失败假设，不以单次命中或少量案例证明策略有效。

## 9. 暂不需要的复杂度

当前不要引入：

- Kubernetes、多节点采集或消息队列。
- 公网 Dashboard 和自建登录系统。
- PostgreSQL、时序数据库或实时流处理平台。
- 双区域热备和自动交易。

当 SQLite 超过约 20 GB、查询持续影响采集、单轮接近 5 分钟，或研究证明需要更高频数据时，再评估数据库和采集架构升级。
