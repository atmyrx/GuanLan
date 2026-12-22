# GuanLan 公开定时任务模板（原版 VCP 开箱即用）

本目录提供**脱敏、零私人宿主依赖**的标准任务提示词模板，供直接安装 GuanLan 插件的原版 VCPToolBox 用户复制使用。

## 为什么采用「`daily_brief` + `daily_pack`」两步取数？

早期靠大模型串行调用 40–60 次底层行情/选股/账本接口拼素材，容易带来两个问题：
1. 上下文膨胀（超过 64K/128K 窗口，或触发网关 HTTP 524 超时）；
2. 单次联网筛选耗时过长（撞爆宿主 300s 超时）。

现在插件内部已完成确定性聚合：
- **`daily_brief`（`view=plain`）**：负责实盘 + 模拟盘的精确估值与内部三角对账。
- **`daily_pack`**：一次只读返回市场环境、市场广度、申万行业轮动摘要、趋势终池与左侧双轨池（含 `event_flags` 排雷标红）、实盘/模拟盘风险卡（含 `needs_deep_review` 自动分诊）以及待办/盲评计数。

两次调用通常仅占 ~10–20 KB，**无需魔改 VCP 公共宿主，无需高额上下文预算**，让大模型把轮次留给真正需要研究与判断的焦点标的。

## 新用户冷启动兼容性

| 本地环境状态 | `daily_pack` 行为 | 提示词处理方式 |
| :--- | :--- | :--- |
| 全新安装、无实盘/模拟账本 | `holdings.*.status = "empty"`，不报错 | 如实标注“暂无活跃持仓” |
| 尚未运行过 `funnel_daily` | `pools.*.status = "not_built_yet"` 并附操作提示 | 按需启动 `funnel_daily` 或直接研究关注标的 |
| 未配置 `TUSHARE_TOKEN` | 在线接口降级或走免费兜底，单段标 `unavailable` | 不编造缺失数据，继续完成其余可用段落 |
| 无本地三年历史 SQLite 库 | 左侧池自动降级绝对估值口径，不影响 `daily_pack` | 正常阅读 `valuation_basis` 说明 |
| 未开启 `GUANLAN_BOOKING_FOLLOWUP_ENABLED` | `pending.booking_followup.status = "disabled"` | 跳过复核待办段 |

## 文件清单

- [`daily_report_template.md`](./daily_report_template.md)：标准盘后日报提示词模板（四栏输出，不含任何个人邮箱、企微 ID、账户规模或私人路径）。

## 使用方式

1. 在 VCPTaskAssistant 新建或编辑盘后任务（建议工作日收盘后，如 `21:05`）；
2. 将 `daily_report_template.md` 正文粘贴进任务提示词；
3. 按你自己的偏好配置投递方式（仅会话输出 / 你自己的邮件或企微插件）；
4. 如需全市场选股池，可先在日常对话或盘前运行一次 `funnel_daily`。
