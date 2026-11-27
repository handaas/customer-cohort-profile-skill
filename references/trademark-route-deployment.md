# 历史商标路由部署记录（画像 MCP 43 → 46 个产品）

> 历史记录，仅对应旧版有状态 MCP。新版必须与 Skill 配套，MCP 只提供查询工具；请按[当前接入说明](../README.md)使用，不执行本页旧部署步骤。

本文用于把「商标统计 / 商标概况 / 商标明细」三个产品与 `trademark`（商标与品牌）话题同步到另一套画像 MCP 与 Skill 环境。本次只新增产品和话题，不改快照格式、不迁移已有报告、不新增凭证。

## 0. 本次变更
- 新增产品（`topic=trademark`）：
  - 商标统计 `66d5b7df537c3f61d646c2dc`
  - 商标概况 `671357d127ab3417e1f3f21b`
  - 商标明细 `6713537822fc5904b878fbcc`
- 产品白名单 43 → **46**；专题话题 17 → **18**；服务端专题产品 36 → **39**。
- 数据口径：三个产品均为资料快照，不做期间过滤；商标数量/类别不等于品牌价值、当前使用或商品销售。
- 成功标志：十板块覆盖表出现「商标与品牌资产数据 · 已查询 N 家，M 家有记录」；特征重要度出现「商标与品牌布局」。

## 1. 发布物与验收值

服务端根目录：`/Users/sunjackson/Project/handaas-mcp-server/customer-cohort-profile-mcp-server/`
Skill 根目录：`/Users/sunjackson/Project/handaas-skills/customer-cohort-profile-skill/`

| 侧 | 文件（相对根目录） | 关键改动 | 验收值 |
|---|---|---|---|
| 服务端 | `server/product-routes.json` | 追加 3 个商标产品 | 46 个产品；3 个 `topic=trademark` |
| 服务端 | `server/mcp_contract.py` | `TOPIC_KEYS` 加 `trademark`；产品元数据复用共享路由表；进度上限由产品数推导 | 46 产品、39 专题产品、18 话题、进度上限 46 |
| 服务端 | `server/gateway.py` | 白名单改为集合一致性校验，不再写死数量 | 与共享路由集合一致，模块可导入 |
| 服务端 | `server/execution.py` | 进度上限由共享路由数推导 | 与路由数一致（本批 46） |
| 服务端 | `README.md` | 产品数量说明 | 46 个数据产品 |
| 服务端 | `tests/test_portrait_service.py` | 契约断言与话题期望 | 46 / 18 / 46 / 46，含商标三元组 |
| Skill | `assets/product-routes.json` | 与服务端逐字节一致 | sha256 `0deec684536e41bca18fb38d93db67a29aab20b8dafc3ce2846620043f74ecfd` |
| Skill | `scripts/forms.py` | `TOPICS` 增加 `trademark='商标与品牌'` | 18 个话题 |
| Skill | `scripts/analysis.py` | `TOPIC_ORDER`、`TOPIC_LABELS` 增加商标 | 18 个话题 |
| Skill | `scripts/report_model.py` | `TOPIC_LABELS` 增加商标 | 18 个话题 |
| Skill | `tests/test_new_topic_metrics.py` | 路由总数断言 | `len(ROUTES) == 46` |
| Skill | `references/api_reference.md`、`analysis.md`、`board-data-modeling.md`、`report-blueprint.md` | 43 → 46；商标产品移入“已接入” | 文档计数与路由表一致 |

本次常量收敛还修改了 `server/common.py`、`server/store.py`、`server/planning.py`、`server/evidence.py`；按提交 `56e18b6` 整体同步，不要只替换路由表。

Skill 侧变更提交：`03c6f0c`；服务端是独立仓库，本次代码提交 `56e18b6`（含商标路由与常量收敛），部署按该提交整体同步。

## 2. 前置检查
- [ ] 目标服务端 `.env` 已有现有网关凭证：`INTEGRATOR_ID`、`SECRET_ID`、`SECRET_KEY`。**不要**新增或打印凭证。
- [ ] 网关账号已开通 3 个商标产品。未开通时接口会返回 `upstream_denied` / `upstream_rejected`，不要带病发布。
- [ ] 目标环境可启动 `customer-cohort-profile-mcp-server`；本地或共享目录能解析路由 `source` 指向的 `handaas-mcp-catalog` 文档。
- [ ] 备份目标环境中的 6 个服务端文件与 9 个 Skill 文件（或整目录快照）。
- [ ] 确认连接方式：
  - HTTP：`CUSTOMER_COHORT_PROFILE_MCP_URL` + `CUSTOMER_COHORT_PROFILE_MCP_TOKEN`
  - stdio：`CUSTOMER_COHORT_PROFILE_MCP_SERVER_PATH` 或 `HANDAAS_MCP_SERVER_ROOT`
- [ ] 付费提醒：部署验收不需要重跑全量；只有在确认网关授权后才做小样本取数。

## 3. 同步步骤
- [ ] 按服务端提交 `56e18b6` 同步（`git checkout 56e18b6` 或复制 `server/` 全量代码）；只替换 `product-routes.json` 不足以获得常量收敛后的版本。
- [ ] 同步 Skill 的 9 个文件；或直接检出 `03c6f0c`。
- [ ] 清理字节码缓存：删除两端的 `server/__pycache__`、`scripts/__pycache__`。若用 `rsync -a` 保留 mtime，旧 `.pyc` 可能让服务端仍加载 43 产品版本。
- [ ] 校验两份路由表完全一致且为 46 个产品：

```sh
shasum -a 256 \
  /Users/sunjackson/Project/handaas-skills/customer-cohort-profile-skill/assets/product-routes.json \
  /Users/sunjackson/Project/handaas-mcp-server/customer-cohort-profile-mcp-server/server/product-routes.json
# 期望两者均为 0deec684536e41bca18fb38d93db67a29aab20b8dafc3ce2846620043f74ecfd
```

- [ ] HTTP 部署重启服务；stdio 部署在下次客户端启动时自动加载。
- [ ] 重新生成深查确认单：`python3 scripts/compose_report.py --run <批次> --review-snapshot <快照>`。旧确认单不含商标话题，不要手工往旧导出 JSON 里塞产品。
- [ ] 打开新表单，确认「商标与品牌」可选、包含上述 3 个产品。

## 4. 验收
- [ ] 服务端测试：

```sh
cd /Users/sunjackson/Project/handaas-mcp-server/customer-cohort-profile-mcp-server
python3 -m pytest -q          # 期望 10 passed
python3 - <<'PY'
from server import mcp_contract, gateway
print(len(mcp_contract.ALL_PRODUCT_IDS), len(mcp_contract.TOPIC_KEYS))
print('trademark' in mcp_contract.TOPIC_KEYS)
PY
# 期望输出：46 18，True
```

- [ ] 契约：`portrait_plan_topics` 的 `selections.items.oneOf` 有 `topic=trademark` 分支，`product_ids` 枚举为 3 个商标 ID；`portrait_get_run` 的 `products_total/products_completed.maximum` 均为 46。
- [ ] Skill 测试与工具发现：

```sh
cd /Users/sunjackson/Project/handaas-skills/customer-cohort-profile-skill
python3 -m pytest -q          # 期望 166 passed
python3 scripts/mcp_client.py tools   # 期望 7 个 portrait_* 工具，transport 与部署方式一致
```

- [ ] 离线端到端：`--review-snapshot <快照>` 生成的 HTML 确认单出现「商标与品牌」；旧交付与旧快照不受影响。
- [ ] 取数端到端（确认已授权后执行，会计费）：对一个小样本或现有快照只加商标话题，预期覆盖状态为 `observed` / `zero` / `not_returned`，不能出现整块空白；十板块表显示「商标与品牌资产数据 已查询 N 家，M 家有记录」。
- [ ] 本机已验证的参照结果（仅供参考，不要在新环境重复全量）：172 家名单，10/10 板块；商标统计覆盖 172 家、79 家有记录、403 条明细；特征重要度「商标与品牌布局」1.02%（79/172）；快照 `snap_5acd65797cb6208f9db0500e3b903f3a`。

## 5. 回滚
- [ ] 恢复备份的 6 个服务端文件与 9 个 Skill 文件。
- [ ] 确认路由表回到 43 个产品；`TOPIC_KEYS` 去掉 `trademark`；契约恢复 43 / 36 / 17；Skill 的 `TOPICS`、`TOPIC_ORDER`、`TOPIC_LABELS` 去掉商标。
- [ ] 重启服务（HTTP）或重新启动客户端（stdio），并清理 `__pycache__`。
- [ ] 不删除快照与历史交付；旧快照不依赖新路由，无需迁移。
- [ ] 若网关未开通商标产品，按回滚处理，不要把含商标话题的表单投放给业务。

## 6. 已知限制
- 商标三产品是快照：可能返回真实零、也可能未返回；本批 79/172 家有商标记录，统计字段对已查询企业可为 0。
- 商标数量、类别和状态不能解释为品牌价值、当前使用、市场地位或商品销售。
- 产品、话题与进度上限由 `server/product-routes.json` 推导，协议枚举/视图/错误码集中在 `server/common.py`；测试固定 46/18 作为发布规格。同步时按服务端提交整体替换并跑两端测试。
- 服务端是独立仓库（`handaas-mcp-server/customer-cohort-profile-mcp-server`），本次提交 `56e18b6`；Skill 侧商标话题提交 `03c6f0c`。
- Excel“证据索引超过 65,530 个内部链接”的警告与本次商标路由无关，数据行仍在。

## 7. 变更记录
| 日期 | 变更 | 验证 |
|---|---|---|
| 2026-11-27 | 新增商标三产品与 `trademark` 话题；43 → 46 | 服务端 10 项、Skill 166 项测试通过；172 家报告 10/10 板块，79 家有商标记录 |
