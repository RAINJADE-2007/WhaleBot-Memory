# MemoraX 接入说明（T2「越用越懂你」）

- 更新：2026-12-18｜适配器：t2_memorax.py｜目标 API：MemoraX API v0.1.0（2026-11-06）
- 接入位置：t2_memory.py 的 data plane 通过 MemoraXBackend 调用 t2_memorax.MemoraXClient；sim/empty 为离线对照。
- **诚实边界（先读）**：本会话没有 MEMORAX_API_KEY，**没有访问过真实 MemoraX 服务**；协议/错误/脱敏由本地 mock 验证（tests/test_t2_memorax.py 49 项通过；tools/check_memorax.py --mock / --mock --write PASS）。真实鉴权、raw 返回形状、filters 嵌套、错误码、配额、任务保留与删除能力均**待真实 Key 验证**。

---

## 1. 当前验证状态

| 项目 | 状态 | 证据 |
|---|---|---|
| 端点/鉴权/请求字段/错误映射 | 已由本地 mock 验证 | tests/test_t2_memorax.py（49 项通过） |
| Add → Status/Wait → Search → search_items 闭环 | 已由本地 mock 验证 | test_add_status_wait_search_items_full_chain |
| filters 形状、top_k、超时、非法 JSON、401/403/422/429/5xx、脱敏 | 已由本地 mock 验证 | 见测试清单 |
| tools/check_memorax.py 只读/写入/无 Key/占位符/JSON | 已由本地 mock 与子进程测试验证 | CheckToolTests |
| 与 t2_memory.MemoraXBackend 联调 | 已由 mock 测试覆盖 | tests/test_t2_memory.py::MemoraXBackendTests（write/search/pending delete） |
| 真实服务连通性、Key 权限、真实响应布局、配额/延迟 | **未验证（待真实 Key）** | 环境无 MEMORAX_API_KEY；见 §8 |

---

## 2. 快速开始

PowerShell（不要写进仓库、脚本或终端历史）：

~~~powershell
$env:MEMORAX_API_KEY  = "<your-key>"
$env:MEMORAX_BASE_URL = "https://platform.memoraxai.com"   # 可省略；不要带末尾 / 或 /v1
~~~

按顺序验证（仓库根目录，Windows 建议加 -B -X utf8）：

~~~bash
# 0) 只检查配置，不联网
python -B -X utf8 tools/check_memorax.py --config-only
# 1) 默认只读：发起 1 次 Search 健康检查，不写入
python -B -X utf8 tools/check_memorax.py
# 2) 写入一条合成记录 -> 轮询任务 -> 检索验证（会留数据；v0.1.0 无公开删除）
python -B -X utf8 tools/check_memorax.py --write
# 3) 离线自测（本地 127.0.0.1 mock，不访问真实服务，假 Key）
python -B -X utf8 tools/check_memorax.py --mock
python -B -X utf8 tools/check_memorax.py --mock --write
# 4) 真实后端跑 T2 Demo / 验收
python -B -X utf8 demo_t2.py --backend memorax
python -B -X utf8 tools/eval_t2_replay.py --backend memorax --strict
~~~

约定：

- 默认**只读**：只调用 health()（一次 Search，top_k=1，output_mode=raw），不写入；--config-only 完全不联网。
- --write 才写入；内容为合成记录（默认 user_id=whalebot-t2-smoke-user、agent_id=whalebot-t2-smoke-agent、app_id=whalebot-t2-smoke-app）。
- **警告**：v0.1.0 没有公开删除接口，--write 写入的合成记录可能无法通过 API 删除；不要写入真实个人数据。
- --mock 启动本地 127.0.0.1 模拟服务，使用假 Key，输出 service=mock-local、verified_against_real_service=false；只能证明脚本与协议，不能证明真实服务可用。
- --json 失败时也输出 JSON；--debug 调试日志只写 stderr，且只含方法/路径/状态，不含密钥或正文。
- 退出码：0 通过；1 smoke/API/网络失败；2 配置缺失/无效（无 Key、占位符、非法 base URL、用法错误）；130 中断。
- 本机实测：--mock PASS（writes=0, searches=1）；--mock --write PASS（writes=1, status_calls=2, memories=1）；--config-only 无 Key exit 2。

---

## 3. 环境变量与配置

| 环境变量 | 默认 | 说明 |
|---|---|---|
| MEMORAX_API_KEY | 无（缺失即报错） | 以 Authorization: Token <key> 发送；Add 需要 write 权限，Status/Search 需要 read 权限；只从环境变量/服务端读取 |
| MEMORAX_BASE_URL | https://platform.memoraxai.com | 文档要求不含末尾 / 或 /v1；客户端容错去掉末尾 / 与 /v1，并拒绝带用户名密码、查询串或片段的地址 |
| T2_MEMORY_BACKEND | auto | auto｜sim｜memorax｜empty；auto 在有 Key 时选 memorax，否则 sim（.env.example 示例为 sim） |

客户端：MemoraXClient(base_url=None, api_key=None, timeout=30.0, transport=None, sleep=time.sleep, poll_interval=0.5)。

- base_url/api_key 为 None 时读环境变量；显式传入优先。缺 Key、Key 含空白/控制字符、非法 base URL、非法 timeout、非法 transport/sleep 均在构造时抛 MemoraXConfigError（kind=config，不打印 Key）。
- timeout 是单次 HTTP 超时；wait() 另有总预算（默认 90s），单次状态请求取 min(client_timeout, remaining)。
- transport 可注入（Transport 协议：request(method, url, *, headers, body, timeout) -> TransportResponse）；默认 UrllibTransport（纯标准库 urllib.request，不依赖 requests/httpx）。
- sleep 可注入（默认 time.sleep），便于测试轮询。
- 客户端暴露 .api_key（t2_memory 健康检查读取）、.base_url、.timeout、.api_key_configured、.config_summary()；repr()/str()/日志/异常均不含 Key。
- API Key **只**用于向当前配置的 base URL 发 Authorization 头；不要把它发给 mock、日志、前端或第三方。

---

## 4. 接口映射（v0.1.0）

| 能力 | 端点/方法 | T2 使用 |
|---|---|---|
| 写入记忆 | POST /v1/memories/add | 写入 [T2MEM v1] 结构化记录（mode=raw；content_type=auto；async_mode=true；user_id/agent_id/app_id/session_id/metadata/messages） |
| 查询写入状态 | GET /v1/memories/add/status/{task_id} | add 后轮询到 success；failed/超时/未知状态报错（不伪装成功） |
| 检索记忆 | POST /v1/memories/search | 按 user_id + query + filters（agent_id/app_id/session_id/created_at）；mode=fast、output_mode=raw、top_k；解析 memory 文本为 T2MEM 记录 |
| 健康探针 | 无公开只读探针 | health() 发起一次真实 Search（top_k=1、output_mode=raw），不写入；消耗 1 次检索配额 |
| 删除/编辑/列表 | **无公开接口** | MemoraXBackend.delete() 返回 pending=True, supported=False；本地 tombstone/级联只属于控制面，不能宣称云端已删 |

### 4.1 Add

- 必填：user_id、messages（[{role: user|assistant, content, timestamp(毫秒)}]）；默认 async_mode=true、content_type=auto、mode=raw。
- 可选：agent_id、app_id、session_id、metadata（T2 记录信封：t2_schema、t2_kind、t2_local_id、source 等）。
- 响应：202 + task_id（或 status accepted）；客户端 task_id_of 提取；失败映射为 MemoraXError 子类（带 status/code/reason/request_id/task_id，脱敏）。
- 待真实验证：raw 返回是否原样保留 [T2MEM v1] 信封；content_type=auto 对中文学习记录的处理；异步任务保留时长与配额。

### 4.2 Status/Wait

- 状态：processing/accepted/queued/pending/running/in_progress 视为处理中；success/completed/done 成功；failed/error 失败；未知状态立即报 invalid_response，不空转。
- wait(timeout, interval)：轮询直到终态或超时；超时抛 WaitTimeout（含 task_id）；失败含 error/code/request_id；参数非法在请求前报错。

### 4.3 Search 与 filters

- 参数：user_id、query、top_k（默认 8）、mode=fast、output_mode=raw；filters 支持 agent_id/app_id/session_id/created_at（与文档字段一致）；T2 传入 agent_ids（T2 为 profile/detail 两个逻辑 agent）与 app_ids；支持单值简化、多值 or 合并去重、时间转 UTC ISO、raw filters 透传/合并；非法组合在发请求前报错。
- 响应解析：search_items 兼容 data.data / data / 其他包装；提取 id/memory/score；保留 raw 供解析；limit 边界与错误校验。
- T2 记录解析：parse_records 从返回文本解析 [T2MEM v1] 信封，校验 user_id/kind/category/slot；解析失败不猜测、不伪造命中。
- 待真实验证：output_mode=raw 的精确返回字段、多 agent or 是否被真实服务接受、created_at 过滤行为、top_k 上限、配额/限流。

---

## 5. T2Memory 与后端映射

- MemoraXBackend.write_record：把 T2Memory 传入的结构化记录用 [T2MEM v1] 编码，Add(raw) → wait(success) → 返回 task_id 作为 remote_id；失败抛 T2BackendError。
- MemoraXBackend.search：按 T2 逻辑 agent（t2-profile / t2-detail）与 app_id 检索，output_mode=raw；把 RemoteHit 交回 T2Memory 的解析器。
- MemoraXBackend.delete：v0.1.0 无 delete → DeleteResult(deleted=False, pending=True, supported=False)；T2Memory.forget/forget_source 仍会本地标记 forgotten、停止召回、写 tombstone；云端删除 pending。
- 控制面 / 数据面：T2Memory 的本地 SQLite 只存 ID/槽位/指纹/来源/状态/时间/remote task id，不存正文；正文在 MemoraX/sim；空实现下无本地回退。
- sim 与 real 的差异：sim 用 SQLite 词法检索并可删本地记录；真实 MemoraX 用语义检索但无 delete；演示与文档必须区分，不把 sim 当真实。

---

## 6. 错误处理与密钥脱敏

- 错误分类：config（缺/非法配置，不发请求）、auth（401/403）、validation（400/422 等）、rate_limit（429，含 Retry-After）、server（5xx）、timeout、invalid_response（非法 JSON/数组/未知状态）、connection。
- 错误对象带 status/code/reason/request_id/task_id（可得时）；raw 失败体截断并脱敏；不打印 Key。
- 日志：--debug 只输出方法/路径/状态；异常/repr 不含 Key；测试覆盖 401 脱敏、占位符 Key、无 Key、非法 JSON、HTML 错误体、超时、连接错误等。
- 注入：transport/sleep 可注入，测试不访问外网；mock server 只绑定 127.0.0.1。

---

## 7. check_memorax.py 工具

| 模式 | 行为 | 是否联网 | 备注 |
|---|---|---|---|
| --config-only | 校验 env/配置 | 否 | 无 Key/占位符 exit 2 |
| 默认（无 --write） | 一次只读 Search 健康检查 | 是（真实地址） | 不写入；消耗 1 次检索 |
| --write | 写入一条合成记录 → wait → Search 验证 | 是 | 记录可能无法删除；不要写真实数据 |
| --mock | 本地 127.0.0.1 mock 只读自测 | 否（仅本地） | service=mock-local；verified_against_real_service=false |
| --mock --write | 本地 mock 上 Add→Status→Search 闭环 | 否（仅本地） | 最新实测 PASS |
| --json | stdout JSON（失败也输出） | 视模式 | 便于留证/脚本 |
| --base-url | 覆盖 MEMORAX_BASE_URL（不能与 --mock 同用） | 是 | 指向受控测试网关 |

退出码：0 通过；1 smoke/API/网络失败；2 配置/用法错误；130 中断。凭据只读 MEMORAX_API_KEY（无 --api-key 参数，避免 shell 历史泄漏）。

---

## 8. 待真实 Key 验证清单

| 优先级 | 待验证项 | 验证方式 |
|---|---|---|
| P0 | 真实连通性、Authorization: Token 鉴权、读写权限、429/401 实际错误体 | 跑 check_memorax --config-only → 只读 → --write；记录 request_id/code/reason（脱敏） |
| P0 | mode=raw + content_type=auto 下 [T2MEM v1] 是否原样返回、parse_records 是否稳定解析 | --write 后 Search；核对返回正文；必要时调整 content_type/mode 或解析降级 |
| P0 | filters：agent_id/app_id/session_id/created_at 是否为 eq；多 agent 是否用 or；or 嵌套在 and 内是否被接受 | --write + Search；如不接受，降级为逐 agent/逐 session 查询后合并去重 |
| P1 | output_mode=raw 的精确响应布局、top_k 上限、limit 边界 | 真实响应与 search_items 对照；记录实际字段 |
| P1 | 429 Retry-After、400/409/422 实际 code、5xx/代理 HTML/非 JSON、X-Request-Id | 构造非法参数/限流；按当前映射验证并记录实际值 |
| P1 | 配额/限流/延迟/任务保留时间/并发 | 小流量压测；记录延迟/错误率/任务状态；不编造数字 |
| P2 | 删除/编辑/列表能力是否上线 | v0.1.0 无公开接口；如后续提供，新增适配器方法 + 真实测试 + 更新撤回语义 |
| P2 | 真实模式下撤回：本地 forgotten + 停止召回 + 云端 pending 的记录 | 撤回后重新 Search；核对不再命中、控制面状态、pending 说明 |
| P2 | 真实 MemoraX 对照 empty：承重墙在真实服务下也成立 | --backend memorax 跑 demo/eval 对照 empty |

验证记录要求：命令、日期、commit、脱敏后的 request_id/task_id/响应摘要、通过/失败；失败如实写进报告与视频，不伪造。

---

## 9. 安全与密钥管理

- 只从环境变量/服务端读取 Key；不写进代码、README、视频、日志、前端或 git；本仓库测试只用明显假的 Key，且只访问 127.0.0.1 mock。
- 使用最小权限 Key：只读验证用 read 权限；--write 需要 write 权限；泄露后立即在控制台撤销/轮换。
- --mock 使用假 Key 且只绑定 127.0.0.1；不能把 mock 结果说成真实 MemoraX。
- --write 只写合成记录；不要写入真实聊天记录/个人数据；写入前确认 user_id/agent_id 为合成值。
- 控制面不存正文；empty 下不得从本地泄漏正文；真实模式撤回不能宣称云端已删。
- 网络：默认系统代理；mock 自测显式禁用代理；生产使用 HTTPS 官方地址；客户端拒绝 base URL 中带用户名/密码、查询串或片段。

---

## 10. 诚实边界（必须如实陈述）

- 真实 MemoraX：**未验证**（无 Key）；本文所有「真实」均为待验证，不拿 mock/sim 冒充。
- sim 是离线词法模拟，不代表真实语义召回；sim 指标不能当真实服务指标。
- 第 7 天回答是确定性上下文预览，不是 LLM 最终回复；未接 LLM 抽取/最终回复。
- 云端删除：v0.1.0 无公开 delete；真实模式 pending；不能证明已删；sim 的 deleted=true 仅本地模拟。
- 预置 7 条输入为虚构；无真实用户数据；无 70 天聊天记录；旧 55 分自评已废弃。
- 旧插件仍有剩余局限（非主人删除来源、双召回路径、日志探针等），见 docs/T2_REVIEW_REPORT.md。

---

## 11. 验证记录（本会话）

- tests/test_t2_memorax.py：49 项通过（Add 字段/UTF-8/时间戳、校验不发请求、Add→Status→Wait→Search→search_items 闭环、filters 形状、top_k、created_at 转换、401/403/422/429/5xx、非法 JSON/数组、超时、连接错误、脱敏、配置、transport、check_memorax 工具）。
- tests/test_t2_memory.py::MemoraXBackendTests：mock 后端 write→search→pending delete。
- check_memorax --mock：exit 0，writes=0/searches=1，verified_against_real_service=false。
- check_memorax --mock --write：exit 0，writes=1/status_calls=2/memories=1，marker_found=true。
- check_memorax --config-only（无 Key）：exit 2（预期）。
- 真实 MemoraX：**未运行**；未做真实 Key/配额/任务保留/响应布局验证。

---

## 12. 文件与参考

- 适配器：t2_memorax.py；后端集成：t2_memory.py（MemoraXBackend / create_backend）；T2 验收：tools/eval_t2_replay.py；工具：tools/check_memorax.py；测试：tests/test_t2_memorax.py、tests/test_t2_memory.py。
- 文档：README.md、PROJECT_REPORT.md、docs/T2_REVIEW_REPORT.md、docs/T2_QA.md、docs/T2_MEMORY_CARD.md。
- MemoraX 开发者文档（v0.1.0，2026-11-06）：https://www.memoraxai.com/docs/api/zh/ —— Add / Add Status / Search；无公开 delete/update/list/get。
- 调研笔记：工作区 _whalebot_review/audit/memorax_api.md（不随仓库提交）。
