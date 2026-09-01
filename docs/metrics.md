# 指标语义审计与 Agent 约束

本文是仓库内指标命名、解释和后续实现的事实基线。它描述的是**当前代码实际计算的指标**，不是对 Binance 用户分组、交易者身份或策略有效性的外部背书。

## 1. 数据口径基线

Smart Signal 数据来自 Binance 页面内部接口
`/bapi/futures/v1/public/future/smart-money/signal/overview?symbol=...`。采集器对同一响应分别解析 `trader` 和 `whale` 字段，接口地址及采集入口见 [`collector.py`](../src/smart_signal/collector.py#L179-L201)。解析器将 `Traders` / `Whales` 前缀映射为多空持仓量、账户数和平均开仓价，见 [`parser.py`](../src/smart_signal/parser.py#L116-L153)。

必须按以下边界理解这些数据：

- `whale` 和 `trader` 是 Binance 响应字段所代表的分组，不等于经过本项目验证的“庄家”“机构”或“聪明钱”。
- 当前代码和仓库内没有 Binance 对两个分组的完整定义、筛选规则、去重规则或稳定性保证。
- 当前代码不能证明 `whale` 与 `trader` 互斥。凡是把两个分组相加的指标，都存在重复计数和口径失真的可能。
- `position_qty` 是 Binance 原始数量字段经数值标准化后的结果；不要在缺少合约规格验证时把它统一解释为 USDT 价值、账户资金或可跨币种直接比较的资本量。字段落库定义见 [`db.py`](../src/smart_signal/db.py#L17-L29)。
- 比值计算遇到缺失分子、缺失分母或零分母时应返回空值；当前通用实现见 [`db.py`](../src/smart_signal/db.py#L808-L817)。

## 2. 指标逐项审计

### P

- **代码字段**：`P_whale_position_long_short_ratio`
- **当前公式**：`whale_long_qty / whale_short_qty`
- **数据来源**：Smart Signal 响应中的 `longWhalesQty` 和 `shortWhalesQty`，解析映射见 [`parser.py`](../src/smart_signal/parser.py#L125-L150)，聚合与公式见 [`db.py`](../src/smart_signal/db.py#L642-L645) 和 [`db.py`](../src/smart_signal/db.py#L751-L754)。
- **能声称**：在同一交易对、同一快照桶内，Binance `whale` 分组的多头数量与空头数量之比。
- **不能声称**：全市场持仓多空比、真实巨鲸总仓位、资金多空比、庄家方向或未来价格方向。
- **建议中文名**：`P Binance 大户组持仓量多空比`。
- **审计结论**：公式本身清晰，但“持仓量”必须保留分组和来源限定。

### A

- **代码字段**：`A_whale_account_long_short_ratio`
- **当前公式**：`whale_long_accounts / whale_short_accounts`
- **数据来源**：Smart Signal 响应中的 `longWhales` 和 `shortWhales`，解析映射见 [`parser.py`](../src/smart_signal/parser.py#L125-L150)，公式见 [`db.py`](../src/smart_signal/db.py#L744-L755)。
- **能声称**：Binance `whale` 分组中，被接口计入多头与空头的账户数之比。
- **不能声称**：独立自然人数量之比、资金规模之比、全市场账户多空比。代码无法验证一个账户是否同时出现在多空统计中，也无法验证 Binance 的账户筛选与去重方式。
- **建议中文名**：`A Binance 大户组账户数多空比`。

### G

- **代码字段**：`G_trader_account_long_short_ratio`；旧字段 `G_market_account_long_short_ratio` 仅作为兼容别名。
- **当前公式**：`trader_long_accounts / trader_short_accounts`
- **数据来源**：Smart Signal 响应中的 `longTraders` 和 `shortTraders`，解析映射见 [`parser.py`](../src/smart_signal/parser.py#L125-L150)，公式见 [`db.py`](../src/smart_signal/db.py#L746-L755)。
- **能声称**：Binance `trader` 分组中，被接口计入多头与空头的账户数之比。
- **不能声称**：全市场账户多空比。当前代码没有证据证明 `trader` 等于全部 Binance Futures 账户，也没有接入 Binance 官方全市场账户多空比接口。
- **建议中文名**：`G Binance 交易员组账户数多空比`。
- **审计结论**：代码字段中的 `market` 和界面中的“全市场”都强于可验证语义；后续展示不得继续扩大解释。

### C

- **代码字段**：`C_whale_average_position_ratio`；旧字段 `C_whale_capital_concentration` 仅作为兼容别名。
- **当前公式**：`P / A`，即 `(whale_long_qty / whale_short_qty) / (whale_long_accounts / whale_short_accounts)`，见 [`db.py`](../src/smart_signal/db.py#L753-L759)。
- **等价解释**：当四个字段口径一致且账户集合可比时，公式可化为 `(whale_long_qty / whale_long_accounts) / (whale_short_qty / whale_short_accounts)`，即多头侧平均每账户数量与空头侧平均每账户数量之比。
- **能声称**：在上述前提成立时，表示 Binance `whale` 分组多空两侧的相对平均仓位大小。
- **不能声称**：资金集中度、财富集中度、持仓集中在少数账户的程度。真正的集中度至少需要账户级持仓分布，通常使用份额、HHI、Gini 等统计量；当前只有分组总量和账户数。
- **建议中文名**：`C Binance 大户组多空平均仓位比`。
- **审计结论**：`capital_concentration` 属于过度命名。任何 agent 在未引入账户级分布数据前，不得把该值解释为“集中度”。

### SMR

- **代码字段**：`SMR_smart_money_ratio`
- **当前公式**：直接赋值为 `whale_long_short_ratio`，见 [`db.py`](../src/smart_signal/db.py#L751-L760)。
- **数据来源**：与 P 完全相同。
- **能声称**：仅能作为 P 的兼容别名。
- **不能声称**：独立的聪明钱指标、融合指标、经过绩效筛选的聪明钱仓位或新增因子。
- **建议中文名**：`SMR 大户组持仓量多空比（P 别名）`；更推荐后续弃用 SMR，只保留 P。
- **重复关系**：`SMR == P == whale_long_short_ratio`，三者在当前代码中没有信息增量。研究、排序和模型输入中不得将其视为三个独立特征。

### SMFlow

- **代码字段**：`SMFlow_whale_net_qty_delta`、`SMFlow_whale_net_qty_flow_rate`
- **当前公式**：先计算 `whale_net_qty = whale_long_qty - whale_short_qty`；`delta = current_net_qty - previous_net_qty`；`flow_rate = delta / average(current_total_qty, previous_total_qty)`，其中 `total_qty = whale_long_qty + whale_short_qty`。实现见 [`db.py`](../src/smart_signal/db.py#L748-L783) 和 [`db.py`](../src/smart_signal/db.py#L820-L845)。
- **数据来源**：相邻已查询快照中的 Binance `whale` 分组多空数量。
- **能声称**：`delta` 是大户组净数量在两个已存快照之间的变化；`flow_rate` 是该变化相对于两期平均总数量的归一化值。
- **不能声称**：真实资金流入/流出、主动买卖净流量、链上资金流、成交方向或新增仓位方向。持仓净额变化无法区分开仓、平仓、账户进出分组和 Binance 分组规则变化。
- **建议中文名**：`SMFlow 大户组净持仓量变化`；归一化字段使用 `大户组净持仓变化率（按两期平均总持仓归一）`。
- **缺失值风险**：当前净数量计算用 `or 0.0` 将缺失侧当作零，见 [`db.py`](../src/smart_signal/db.py#L748-L748) 和 [`db.py`](../src/smart_signal/db.py#L777-L783)。单侧采集失败时会制造虚假大幅变化，不能据此触发告警或交易信号。

### combined_group_long_short_ratio

- **代码字段**：`combined_group_long_short_ratio`；旧字段 `market_long_short_ratio` 仅作为兼容别名。
- **当前公式**：`(trader_long_qty + whale_long_qty) / (trader_short_qty + whale_short_qty)`，各分量缺失时被 `or 0.0` 当作零，见 [`db.py`](../src/smart_signal/db.py#L761-L764)。
- **数据来源**：同一 Smart Signal 响应中的 `trader` 与 `whale` 两组数量。
- **能声称**：只可称为两个 Binance Smart Signal 分组的实验性合成数量多空比。
- **不能声称**：全市场持仓多空比、交易所总持仓多空比或 Binance 官方指标。
- **建议中文名**：`交易员组与大户组合成持仓量多空比（实验）`。
- **群体重叠风险**：如果 `whale` 是 `trader` 的子集或两个集合部分重叠，相加会重复计数；当前代码没有集合关系元数据，无法校正。
- **缺失值风险**：缺少任一分组或任一侧时，零填充仍可能产生数值，使“不完整数据”伪装成有效市场比值。

### OI

- **代码字段**：`oi_open_interest`；另有估算字段 `oi_usdt`。
- **当前公式**：`oi_open_interest = Binance payload.openInterest`；`oi_usdt = openInterest * 本地价格快照中的 last_price`，见 [`open_interest.py`](../src/smart_signal/open_interest.py#L113-L125) 和 [`open_interest.py`](../src/smart_signal/open_interest.py#L144-L161)。
- **数据来源**：当前唯一启用实现为 Binance USDT-M Futures REST `GET /fapi/v1/openInterest?symbol=...`，provider 与 URL 构造见 [`open_interest.py`](../src/smart_signal/open_interest.py#L70-L106)。该 provider 在主采集流程中默认可禁用，启用逻辑见 [`collector.py`](../src/smart_signal/collector.py#L256-L266)。
- **能声称**：某交易对在 Binance 返回时点的未平仓量原始数值；`oi_usdt` 只能称为用本地最新价换算的名义价值估算。
- **不能声称**：全交易所 OI、全市场 OI、多头 OI、空头 OI、资金流入或真实保证金规模。OI 的多空合约天然成对，单独 OI 不包含方向。
- **建议中文名**：`Binance 合约未平仓量（原始单位）`；`oi_usdt` 使用 `Binance OI 名义价值估算`。
- **时间与单位约束**：数据库同时保存采集桶 `ts_utc` 和 provider 的 `time_ms`，表结构见 [`db.py`](../src/smart_signal/db.py#L41-L49)。展示和研究必须优先披露来源时点与原始单位；不得默认把所有交易对的 `openInterest` 当作同一种“张数”直接横向比较。

### Delta OI

- **代码字段**：`oi_open_interest_change_rate`；另有 `oi_usdt_change_rate`。
- **当前公式**：`(current_oi - previous_oi) / previous_oi`，金额估算字段使用同样公式，见 [`db.py`](../src/smart_signal/db.py#L785-L788) 和 [`db.py`](../src/smart_signal/db.py#L814-L817)。
- **比较对象**：单币种历史查询按数据库时间倒序取行再反转，以相邻已存行作为 `previous_row`，见 [`db.py`](../src/smart_signal/db.py#L693-L736)。它不保证相邻记录严格间隔五分钟。
- **能声称**：两个相邻已存 OI 快照之间的相对变化率。
- **不能声称**：固定周期 OI 变化、方向性 OI、新增多头/新增空头、资金净流入。出现采集缺口时，变化率对应的实际窗口会变长。
- **建议中文名**：`相邻已存快照 OI 变化率`；只有在校验时间间隔后，才可显示为 `5 分钟 OI 变化率`、`4 小时 OI 变化率`等固定窗口名称。

## 3. 重复与失真清单

| 指标 | 关系或风险 | 当前处理结论 |
| --- | --- | --- |
| `P`、`SMR`、`whale_long_short_ratio` | 完全相同 | 只算一个特征；SMR 仅作兼容别名 |
| `C` | 由 `P/A` 完全派生 | 解释为相对平均仓位，不解释为资本集中度 |
| `combined_group_long_short_ratio` | `trader` 与 `whale` 可能重叠 | 标记实验性合成指标，不称全市场 |
| `SMFlow` | 缺失侧被当作零；相邻时间间隔可能不固定 | 数据完整且时间窗口明确后才可用于信号 |
| `OI`、`Delta OI` | OI 无方向；采集源可被禁用且可能有缺口 | 不推断新增多头/空头，不默认固定周期 |

## 4. Coding Agent 必须遵守的规则

1. **名称不得超出数据证据。** 未接入并验证官方全市场数据前，不得新增或保留“全市场”“市场资金”“庄家”“机构真实仓位”等无来源限定的展示文案。
2. **不得把 Binance 分组标签升级为事实身份。** `whale`、`trader` 必须保留“Binance 分组”语义；“聪明钱”只能作为产品标签，不得作为已验证盈利能力的结论。
3. **不得重复计算因子贡献。** P、SMR 和 `whale_long_short_ratio` 只能选择一个进入排序、打分、回测或模型特征集合。
4. **不得把 C 解释为集中度。** 若产品确需“资金集中度”，必须先增加账户级持仓分布数据、明确定义统计量并补充测试。
5. **不得把 OI 或 Delta OI 解释为方向。** “价格下跌 + OI 上升”只能标记为持仓扩张事件，不能仅凭该组合断言空头建仓、庄家吸筹或做多建仓。
6. **缺失值不得静默当零。** 新增或修改派生指标时，任何必需输入缺失都应返回 `null` 并附带数据完整性状态；不得沿用 `or 0.0` 制造有效数值。
7. **时间窗口必须显式校验。** 所有 `delta`、变化率和回测特征必须使用真实来源时间或采集时间计算间隔；存在缺口时要标注实际窗口，不能只依赖行顺序或五分钟桶标签。
8. **跨源数据必须记录来源与对齐方式。** OI、价格和 Smart Signal 合并时，必须记录 provider、source timestamp、采集时间、桶时间和允许的最大时间偏差。
9. **跨币种比较必须先统一单位。** 在合约规格、面值和价格时点未校验前，不得直接用原始 `position_qty` 或 `openInterest` 做全市场排名或求和。
10. **指标修改必须同步验证。** 修改公式、字段名或中文名时，至少同步更新数据库派生测试、API 契约测试、前端字段映射和本文档；测试需覆盖零分母、单侧缺失、分组缺失、时间缺口与重复指标。
11. **原始数据必须可追溯。** 任何派生指标必须能够回溯到原始 payload、symbol、provider 和来源时点；不得只保存最终比值。
12. **新外部定义必须有证据。** 若后续获得 Binance 官方分组说明或更换数据商，agent 必须记录文档链接、版本/访问日期和字段映射，再调整中文名与可声称范围。

## 5. 当前推荐展示名

| 代码字段 | 推荐中文名 |
| --- | --- |
| `P_whale_position_long_short_ratio` | P Binance 大户组持仓量多空比 |
| `A_whale_account_long_short_ratio` | A Binance 大户组账户数多空比 |
| `G_trader_account_long_short_ratio` | G Binance 交易员组账户数多空比 |
| `C_whale_average_position_ratio` | C Binance 大户组多空平均仓位比 |
| `SMR_smart_money_ratio` | SMR 大户组持仓量多空比（P 别名，建议弃用） |
| `SMFlow_whale_net_qty_delta` | SMFlow 大户组净持仓量变化 |
| `SMFlow_whale_net_qty_flow_rate` | 大户组净持仓变化率（按两期平均总持仓归一） |
| `combined_group_long_short_ratio` | 交易员组与大户组合成持仓量多空比（实验） |
| `oi_open_interest` | Binance 合约未平仓量（原始单位） |
| `oi_usdt` | Binance OI 名义价值估算 |
| `oi_open_interest_change_rate` | 相邻已存快照 OI 变化率 |
