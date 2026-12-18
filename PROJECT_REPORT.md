# WhaleBot-Memory T2 改造报告：让 AI 伙伴第 7 天明显比第 1 天更懂你

| 项目 | 内容 |
|---|---|
| 作品 | 大肥鱼记忆模块：六类显式画像 + 细节记忆 + 来源引用 + 更正/撤回 + 七日重放 |
| 赛道 | **T2「越用越懂你」**（借鉴 T5 的纠错与遗忘机制）；原题不变 |
| 仓库 | https://github.com/RAINJADE-2007/WhaleBot-Memory（分支 t2-optimization） |
| 日期 | 2026-12-18 |
| 运行环境 | Windows + Python 3.13.9；离线 sim/empty 可复现；无 MEMORAX_API_KEY |
| 相关文档 | [README](README.md) · [一页纸](docs/T2_MEMORY_CARD.md) · [Demo 稿](docs/T2_DEMO_SCRIPT.md) · [Q&A](docs/T2_QA.md) · [MemoraX 接入](docs/T2_MEMORAX.md) · [评审说明](docs/T2_REVIEW_REPORT.md) · [ROADMAP](ROADMAP.md) |
| 演示快照 | [t2_report.json](docs/t2_demo_snapshot/t2_report.json) · [t2_transcript.md](docs/t2_demo_snapshot/t2_transcript.md) · [t2_profile.json](docs/t2_demo_snapshot/t2_profile.json) · [t2_day7_context.txt](docs/t2_demo_snapshot/t2_day7_context.txt) |

---

## 0. 摘要

本轮把 T2 从「文档里的本地比赛原型」落成**仓库内可复现的 T2 长期记忆原型 + 旧插件修复 + 提交文档**：

- **T2 原型落库**：t2_memory.py（六类显式画像 + 细节、数据面 sim/memorax/empty、控制面只存元数据、来源引用、身份隔离、旧值替换、更正、撤回、重放幂等、画像上限 16）、demo_t2.py（7 条预置输入、第 1 天冷启动 vs 第 7 天同问、更正、撤回、隔离、重启、空实现）、tools/eval_t2_replay.py（12 项验收）、t2_memorax.py + tools/check_memorax.py、tests/（86 项）。
- **旧插件修复**（task-6）：删除/撤回级联（memory_erasure.py、/关系 忘记/清空、private_memory_blocks）、人物卡外层隐私与 legacy 不回退、bind_by_nick 默认 False；19 项测试。
- **验证**：T2 验收 **12/12**（sim，exit 0）；测试 **86 项通过**（10+8+49+19）；旧 111 基线 **111/111**（25/34/52）在修改后插件上复跑通过；Demo exit 0；MemoraX mock 只读/写入闭环 PASS；真实 MemoraX **未验证**（无 Key）；空实现下产品不成立。
- **诚实**：sim 是离线词法模拟，不是 MemoraX；第 7 天回答是确定性上下文预览，不是 LLM 最终回复；MemoraX v0.1.0 无公开 delete，云端删除 pending；7 条输入为预置虚构历史；全部人物虚构；旧 55 分自评/目标 93 已废弃，不作为成绩。

**最终数字以仓库当前 commit 上实测为准；本报告只记录可复现的运行与明确标注的未验证项。**

---

## 1. 赛道、原题与旧口径更新

- 用户明确：**题目不改，按 T2「越用越懂你」做优化**；保留 T2 主赛道定位，借鉴 T5 的纠错与遗忘机制。
- 旧报告里以下说法已过时，本轮按新状态改写：
  - 「本地比赛原型不在仓库」→ 现在 t2_memory.py / demo_t2.py / 七日重放 / 评测 / 快照均已落库，可复现。
  - 「本版本未接入 MemoraX」→ 旧 0.22.2 插件本身不直接调用 MemoraX；T2 原型通过 t2_memorax.py 适配器接入（sim/memorax/empty）；真实服务待 Key 验证。
  - 「52/52」→ 那只是 shared_interests 一组；三组合计 111/111（choice 25 + judgment 34 + shared 52）。
  - 旧 55 分自评与目标 93 → 主观估分、无实测依据、内部矛盾；**已废弃，不作为成绩或卖点**（见附录 A）。
- 旧插件修复（task-6）已落地；本轮按用户要求保持 T2 原题，仅交付 T2 相关内容；分支与历史说明见 docs/T2_REVIEW_REPORT.md。

---

## 2. T2 评审四点与设计回应

依据手册 T2 章节（第 7-8 页）与通用规则：

| 评审点（手册） | 评审在找什么 | 本作品的设计回应 | 验证证据 |
|---|---|---|---|
| **画像构建** | 哪些信息进画像、哪些留给细节记忆？画像是否「少而准」？ | 六类显式画像（称呼/目标/偏好/牵挂/进展/边界），上限 16 槽；具体事件/原话进细节记忆，按问题检索、不塞进画像；每条带来源、绝对时间、重要度/置信度 | 第 7 天画像 8 槽覆盖六类；细节 3 条；profile cap=16（测试覆盖淘汰低优先槽位）；T2-02、T2-03；test_t2_memory |
| **跨会话一致性** | 人物、称呼、事实在多轮、多天之后是否自洽？ | 同槽位新值替代旧值；同 source 重放幂等；迟到旧事件跳过；更正 supersede 旧记录；重启后回答/画像/引用一致 | day-5 7 点→day-6 8 点；重放/迟到不覆盖；更正 23:00→22:30；重启 same_answer=True；T2-05/06/09 |
| **冷启动设计** | 没有任何历史时，第 1 天体验是否依然成立？ | 第 1 天明确说「还没有关于你的记忆……不会凭空猜」，不假装了解用户；同时告诉用户可提供目标/偏好/边界 | Day 1 画像 0/细节 0/引用 0，回答不含任何标记；T2-01；空实现同样退化为冷启动 |
| **边界感** | 记忆带来「懂」，是否也带来冒犯？隐私如何处理？ | 「边界」作为六类画像之一进入回答约束；跨身份隔离（不同 user_id 独立、跨主体 viewer 拒绝）；控制面不存正文；旧插件人物卡外层隐私修复、删除级联修复；不提交密钥/真实数据 | 边界 23:00→22:30 更正；另一主体 t2:lizi 冷启动、viewer 被拒；T2-07/08；旧插件 19 项测试 |
| **通用：记忆核心性（空实现）** | 把记忆换成空白，产品还剩什么？ | 同控制面/同历史仅替换 EmptyBackend → 第 7 天 8/3/11→0/0/0，回答退化为冷启动，产品核心链路不成立；控制面不存正文、无本地回退 | T2-10；control_plane 无 content 列；test_t2_memory 空实现测试 |
| **T5 借鉴：纠错与遗忘** | 能否更正、撤回并证明不再影响回答？ | 更正 supersede 旧记录；撤回按来源清画像+细节、来源 withdrawn、重放不复活；旧插件侧补全 state.db 级联；云端删除如实标 pending | T2-06/07；demo 更正/撤回；旧插件 19 项测试；云删除待验证 |
| **技术接入要求** | 记忆模型一页纸；写入→检索→使用闭环可视化；预置声明 | 一页纸 docs/T2_MEMORY_CARD.md；开发者视图 t2_profile.json / t2_day7_context.txt；预置/现场、sim/真实、预览/LLM 逐项声明 | 一页纸；快照四文件；T2-11/12 |

### 2.1 为什么不是 T5（也不只是 T2）

- T2 的命题是「越用越懂你」：重点在**画像构建、跨会话一致、冷启动、边界感**；T5 的重点是「让记忆可被看见/修改/删除并证明忘了」。
- 本作品把 T5 的「更正/撤回/删除边界」作为 T2 的**加分与治理能力**，而不是主线：T2 仍以「第 1 天 vs 第 7 天」的体验差异和六类画像为核心证据；撤回/更正是保证「懂你」不变成「记错你、冒犯你」的必要条件。
- 这也是为什么有 12 项验收（T2-01..T2-12）同时覆盖冷启动、画像、一致、边界与 T5 借鉴的更正/撤回。

---

## 3. 记忆设计

### 3.1 记什么：六类画像 + 细节（少而准）

- **六类显式画像**：称呼 / 目标 / 偏好 / 牵挂 / 进展 / 边界；**profile cap = 16 槽**；同槽位新值替代旧值；超上限按重要度/访问/时间淘汰低优先槽位（测试覆盖）。
- **细节记忆**：具体事件、原话、错题、约定等；按问题检索后进入 context，**不进入画像槽位**，避免画像膨胀/噪声。
- **字段**：local_id、user_id、kind（profile/detail）、category、slot、value（数据面）、value_hash（控制面指纹）、source_id、source_at、observed_at、status（active/superseded/forgotten）、importance、confidence、remote_id、pinned、created_at、updated_at、status_reason。
- 写入由显式结构化输入（profile_items / detail_items）驱动，与线上 LLM 抽取同一契约；本轮未接 LLM 抽取器（如实说明）。

### 3.2 数据面 / 控制面

- **数据面**：sim（本地 SQLite 词法模拟）、memorax（真实 MemoraX API；Add raw→Status→Search）、empty（不存不返）。MemoraX 写入用 mode=raw 的 [T2MEM v1] 结构化记录，便于解析与来源回溯。
- **控制面**：本地 SQLite 只存协议元数据（ID、槽位、值指纹、来源、状态、时间、remote_id 等），**不存正文/来源原文**；空实现下没有本地正文可回读、无旧摘要回退。
- 来源与引用：回答中每个结论带 [m-...] 引用；引用可回溯到记录、source_id、绝对时间（demo：11 条引用全部来自 day-1..day-7 或更正来源）。

### 3.3 怎么取：冷启动 → 画像先读 → 细节按问题检索 → 带引用回答

1. 校验当前主体（跨主体 viewer 直接抛 T2PermissionError）。
2. 读六类画像（按类别排序、少而准）。
3. 按问题意图检索细节（sim 为词法检索；MemoraX 语义检索待真实验证）。
4. 组装 context_text（六类画像 + 细节 + 引用索引 + 数据非指令约束 + 冷启动/第 7 天提示）+ 确定性回答预览。
5. 无记忆/空实现：明确说「还没有关于你的记忆，没法判断……不会凭空猜」，不编造。

### 3.4 跨会话一致性：旧值替换、重放幂等、更正、重启

- **旧值替换**：同一 Agent/用户的同槽位新值 supersede 旧值；day-5 的「晚上 7 点」被 day-6 的「晚上 8 点，每次 40 分钟」替代。
- **重放幂等**：同一 source 重复写入 → duplicate_source=True，不重复写入、不复活。
- **迟到旧事件**：换新 source 但 observed_at 更旧 → 跳过（older than active value）。
- **用户更正**：旧记录 superseded、新记录 active；回答改用新值；旧值不再活跃。
- **重启**：重开控制面 + 模拟数据面，回答、画像、引用一致（真实 MemoraX 跨进程召回待 Key 验证）。

### 3.5 边界与隐私

- **边界画像**：边界/禁忌进入回答约束；demo 中 23:00 后不打扰、不催促进度，后更正为 22:30 后不打扰、周末可晚一点。
- **身份隔离**：所有读写按 user_id；跨主体 viewer 拒绝；另一主体 t2:lizi 问同问得到冷启动、无标记。
- **旧插件隐私修复**（本轮）：人物卡外层只放公开安全信息；健康/情绪/感情/家庭/住址位置/边界/传闻只进内层；外层注入不回退 legacy 内层。
- 不提交密钥、真实聊天记录、数据库、个人路径；测试/演示全部虚构。

### 3.6 更正、撤回与云端删除边界（T5 借鉴）

- **更正**：按记录 ID 生成新值，旧记录 superseded；来源/时间更新；新值进入回答；旧值不再活跃。
- **撤回**：按 source_id 清画像 + 细节；来源记 withdrawn；旧 source 重放不复活；其他关键结论保留；旧插件侧跨 state.db/graph.db 级联清理（见第 5 节）。
- **云端删除**：MemoraX v0.1.0 公开文档只有 Add / Add Status / Search，没有 delete/update/list/get；sim 后端删除本地模拟记录（deleted=true），真实模式只能本地标记 forgotten 并停止召回，云端删除标 pending；**不能宣称云端已删**。
- 撤回后可验证：目标与细节不再被召回/进入回答、画像计数下降、重放不复活、其余标记保留。

### 3.7 记忆核心性：空实现对照

同一控制面 SQLite、同一历史，仅把数据面替换为 EmptyBackend（不存、不返正文）：

| 指标 | 完整后端（sim） | 空实现 empty |
|---|---:|---:|
| 第 7 天画像槽位 | 8 | 0 |
| 细节 | 3 | 0 |
| 引用 | 11 | 0 |
| 命中 小满/定积分/先给提示 | 3/3 | 0/3 |
| 控制面元数据仍在 | 是 | 是 |
| 回答 | 六类画像 + 细节 + 引用 | 「还没有关于你的记忆……不会凭空猜」 |
| 产品是否成立 | 是 | **否** |

结论：把记忆数据面替换为空后，第 7 天退化为第 1 天冷启动，T2「越用越懂你」核心链路不成立 → 记忆是承重墙（T2-10）。真实 MemoraX 接通后需用 --backend memorax 对照 empty 再跑一次。

### 3.8 后端与 MemoraX 适配器

| 后端 | 说明 | 当前状态 |
|---|---|---|
| sim | 离线词法模拟；仅 Demo/测试/空实现对照；不是 MemoraX | 已验证（12/12、Demo、86 测试） |
| empty | 空实现；不存不返正文；用于承重墙对照 | 已验证（T2-10） |
| memorax | 真实 MemoraX：Add(raw)→wait Status→Search(raw, agent/app/session filters)；错误分类/超时/脱敏/重试 | 适配器 + mock 已验证；**真实服务待 Key 验证** |

- 配置：MEMORAX_BASE_URL（默认 https://platform.memoraxai.com）、MEMORAX_API_KEY；不硬编码密钥；异常/日志脱敏；API Key 只用于 Authorization: Token 头。
- 错误处理：401/403/422/429/5xx、超时、非法 JSON、任务失败等分类；测试覆盖 49 项（mock）。
- 待验证：raw 返回形状、content_type、filters 中 or 嵌套在 and 内、配额/限流/延迟、delete/update/list 能力；详见 docs/T2_MEMORAX.md。
- 工具：tools/check_memorax.py（默认只读 Search；--config-only；--write 写一条合成记录；--mock 本地 127.0.0.1 mock）。实测：--mock PASS；--mock --write PASS；--config-only 无 Key exit 2；真实未运行。

---

## 4. 演示场景与关键结果（sim 快照）

- **用户**：虚构「阿朵」（t2:aduo）；**时间线**：12-10 第 1 天冷启动；12-11 至 12-16 共 7 条预置输入；第 7 天同问；更正/撤回/隔离/重启/空实现现场执行。
- **第 1 天**（12-10）问「今天学什么」：画像 0 槽、细节 0、引用 0；回答「我这边还没有关于你的记忆……不会凭空猜」。
- **第 7 天**（12-16）同问：画像 8 槽（六类齐全）、细节 3 条、引用 11 条；命中 小满 / 定积分 / 先给提示。
- **旧值替换/重放**：day-5 晚上 7 点被 day-6 晚上 8 点替代；旧 7 点不活跃；day-5 重放 duplicate；迟到旧事件 skipped；问「我晚上几点学习」答晚上 8 点（不含 7 点）。
- **更正**：边界 23:00→22:30（+周末可晚一点）；旧 superseded、新 active；回答用新值、不含旧值。
- **撤回**：撤回 day-2（小满/周三图书馆）→ 清 2 条（画像+细节）；撤回后回答不含小满；其他标记保留；重放不复活；来源 total 9 / withdrawn 1。
- **隔离**：t2:lizi 冷启动；跨主体 viewer 被拒。
- **重启**：same_answer=True；引用 9 条；画像 7 槽。
- **空实现**：8/3/11→0/0/0；回答退化为冷启动；产品不成立。
- **后端**：sim；真实 MemoraX 未运行；预置/现场、sim/真实、预览/LLM 均已声明。

完整证据：docs/t2_demo_snapshot/ 四文件（t2_report.json 约 60KB、t2_transcript.md、t2_profile.json、t2_day7_context.txt）。

---

## 5. 旧插件 0.22.2 修复（task-6）与剩余局限

### 5.1 本轮修复（19 项测试）

1. **删除/撤回级联**：
   - 新增 plugins/astrbot_plugin_relations/memory_erasure.py（erase_user / erase_all，表存在性判断、返回计数、支持部分数据库；保留 life_state/world/books/配对等非个人全局状态）。
   - main.py：/关系 忘记 与 /关系 清空 传入当前 umo；调用 erase_user/erase_all 清 state.db（companion_observations/withdrawals、short_state、emotion、conversation_focus、contact_preferences、proactive_share_receipts、unified_deliveries）并清 graph.db private_memory_blocks；清理运行时缓存/任务；消息如实说明清掉了什么。
   - CompanionState.erase_person + companion_erased_sources：清 observations/withdrawals 同时保留旧 source 墓碑，重放旧 source 不复活；新 source 正常接收。
   - GraphStore/EpisodeMemoryMixin 遗忘/清空时清 private_memory_blocks（含无 person 节点场景）。
2. **人物卡外层隐私**：
   - profile.py 扩展 _OUTER_PRIVATE：健康/情绪/感情/家庭/住址位置/边界/传闻等敏感词；PROFILE_SYSTEM 改为外层只放公开安全信息（身份/学校专业/中性风格），敏感内容只进内层。
   - summary_line(layer='outer') 不再把 legacy 内层 summary/recent/style 回退成外层；render_card/sanitize_profile 兜底；profile_memory.py CLAIM_SYSTEM 同步。
3. **bind_by_nick 默认 False**：
   - main.py 默认配置与 graph.py 默认均为 False；默认不按昵称合并孤儿节点；显式配置 True 或 /关系 绑定 仍可合并。
4. **测试**：tests/test_t2_plugin_fixes.py 19 项，覆盖上述行为、部分数据库/缺库、重放不复活、A/B 用户隔离（保留 B 与全局状态）等。

### 5.2 仍保留的旧插件局限（本轮未修，如实列出）

- 非主人 /关系 删 单 token 走 remove_between，可能删除双方来源；删除按来源授权尚未收紧。
- 双召回路径（默认 QQ vs orchestrator）行为不一致；群聊/复习隔离、私有日志探针（context_probe_enabled）等旧问题仍在。
- 其他多表清理/TTL、错误处理、回填异常文本、config 忽略等仅部分处理（本轮已在 .gitignore 补 config*.json）；旧表长期清理未做。
- AstrBot 运行态未测；webchat 命令鉴权沿用原逻辑；旧 111 只覆盖 CompanionState 上下文文本，不测 main/graph/profile/删除级联/真实 MemoraX。
- 本轮按用户要求保持 T2 原题；其他方向未合并到本 T2 分支，不作为 T2 证据（见 docs/T2_REVIEW_REPORT.md）。

---

## 6. 验证结果

### 6.1 命令与结果（本机 2026-12-18，Python 3.13.9，无 MEMORAX_API_KEY）

| 命令 | 结果 |
|---|---|
| python -B -X utf8 tools/eval_t2_replay.py --strict | **12/12，ok=true，exit 0**（sim） |
| python -B -X utf8 demo_t2.py --backend sim | exit 0；输出四文件 |
| python -B -X utf8 -m unittest discover -s tests -v | **86 项通过**（10+8+49+19；约 9s） |
| python -B -X utf8 tools/eval_choice_context.py --strict | 25/25，exit 0 |
| python -B -X utf8 tools/eval_judgment_context.py --strict | 34/34，exit 0 |
| python -B -X utf8 tools/eval_shared_interests.py --strict | 52/52，exit 0（合计 111/111） |
| python -B -X utf8 tools/check_memorax.py --mock | PASS，exit 0（只读 Search；mock-local） |
| python -B -X utf8 tools/check_memorax.py --mock --write | PASS，exit 0（mock Add→Status→Search） |
| python -B -X utf8 tools/check_memorax.py --config-only（无 Key） | 预期失败，exit 2 |
| 真实 MemoraX 调用 | **未运行**（无 Key） |

### 6.2 T2 验收 12 项（evaluate_t2）

| ID | 检查 | 结果 |
|---|---|---|
| T2-01 | 第 1 天冷启动：无历史依据、不假装了解用户 | 通过（empty=True、0 画像、0 标记） |
| T2-02 | 六类显式画像：称呼/目标/偏好/牵挂/进展/边界齐全且少而准 | 通过（8 槽、六类全覆盖、引用/来源/时间齐全） |
| T2-03 | 第 7 天越用越懂你：同问命中 小满/定积分/先给提示 且引用可查 | 通过（8 槽/3 细节/11 引用；Day1≠Day7） |
| T2-04 | 来源与证据链：画像/细节/回答引用可回溯到 ID、来源与绝对时间 | 通过（used_ids 与引用一致、来源 day-* / correction） |
| T2-05 | 旧值替换与原消息重放：7 点被 8 点替代，重放/迟到旧事件不覆盖新值 | 通过 |
| T2-06 | 用户更正：旧记录 superseded、新记录 active，回答改用新值 | 通过 |
| T2-07 | 用户撤回：小满相关画像+细节失效、不复活、其余仍可用、云端删除如实 | 通过（清 2 条；sim deleted_all=True；真实 pending 逻辑） |
| T2-08 | 身份隔离：另一主体冷启动、无标记；跨主体 viewer 被拒绝 | 通过 |
| T2-09 | 重启恢复：重开控制面/数据面后回答、画像与引用一致 | 通过（same_answer=True；引用 9；画像 7） |
| T2-10 | 空实现对照：同历史/同控制面仅换空后端 → 第 7 天退化为冷启动、产品不成立 | 通过（8/3/11→0/0/0；product_still_works=False） |
| T2-11 | 诚实声明：预置/现场、sim/真实、无 Key 未验证、确定性预览均已标注 | 通过（limitations≥4；live_memorax_verified=False） |
| T2-12 | 审计时间线：ingest/supersede/correct/forget 事件可追溯（不记录正文） | 通过（26 事件；时间线不含被撤回正文） |

### 6.3 快照与复现

- 快照：docs/t2_demo_snapshot/ 四文件；artifacts 已规范化为仓库相对路径（docs/t2_demo_snapshot/...）；不随快照分发 run/ 或本地绝对路径；report 约 60KB。
- 重建：python -B -X utf8 tools/build_t2_snapshot.py（临时运行于 artifacts/t2_snapshot_run，自动规范化路径；不要用 demo --out docs/t2_demo_snapshot 直接覆盖）。
- 旧基线 Windows 临时目录兼容由 tools/_eval_tmp.py + 三个旧 eval 小改处理；临时目录残留已由 .gitignore 的 tools/*-eval-*/ 忽略。

---

## 7. 诚实边界、未验证与失败/限制

1. **真实 MemoraX 未验证**：无 Key；Add mode=raw/content_type、output_mode=raw 返回、filters 嵌套、配额/限流/延迟、delete/update 未验证；mock 仅验证协议与错误路径。
2. **sim 是词法模拟**：不代表 MemoraX 语义召回质量；不能把 sim 指标当真实服务指标。
3. **确定性预览非 LLM 最终回复**：第 7 天回答由规则/模板生成；评测只验证上下文/画像/引用/协议；未接 LLM 抽取与最终回复。
4. **云端删除**：MemoraX v0.1.0 无公开 delete；真实模式只能本地屏蔽并标 pending；sim 的 deleted=true 仅限本地模拟；不宣称云端已删。
5. **AstrBot 运行态未测**：旧插件修复通过单元测试/直调验证；未在真实 AstrBot/QQ/webchat 入口端到端跑；webchat 鉴权沿用原逻辑。
6. **真实用户/长期数据**：无；全部虚构；7 条输入是预置剧本；无 70 天聊天记录；不编造用户反馈。
7. **旧插件剩余局限**：见 5.2；旧 111 不覆盖 main/graph/profile/删除级联；旧表的长期清理与错误处理未完成。
8. **场景规模**：单一虚构用户、7 天、学习陪伴场景；不宣称任意用户/任意领域的泛化效果；画像上限 16 的淘汰仅测试覆盖，未做大规模调参。
9. **抽取**：显式结构化输入而非 LLM 自动抽取；与线上契约一致但未接 LLM。

---

## 8. 与官方评分维度对照（只列证据，不报分数）

> 官方通用评分：记忆核心性 30、产品完成度 25、创新性 20、技术实现 15、现场呈现 10（手册第 19 页）。本轮**不提交数字自评**；旧 55 分/目标 93 已废弃，不作为成绩或预测。

| 维度 | 本作品证据 | 缺口/限制 |
|---|---|---|
| 记忆核心性 30 | 空实现对照下第 7 天退化为冷启动（8/3/11→0/0/0），产品不成立；记忆经数据面（sim/MemoraX 适配器）而非本地正文；控制面只存元数据 | 真实 MemoraX 未验证；真实接 Key 后需用 --backend memorax 对照 empty 再跑 |
| 产品完成度 25 | 可离线运行的 T2 原型 + 12 项验收 + 七日 Demo + 四文件快照 + 一页纸 + Demo 稿 + Q&A + README/报告 | 尚未录 10 分钟视频；未接 AstrBot/LLM 最终回复；单场景；真实服务待 Key |
| 创新性 20 | 六类少而准画像 + 细节分离；来源引用与绝对时间；旧值替换/重放/迟到事件；更正/撤回不复活；空实现；旧插件隐私/级联修复 | 不宣称首创；想法与实现以工程完整性为主；长期效果/真实用户未验证 |
| 技术实现 15 | 数据/控制面分离；控制面无正文；三后端与空实现；MemoraX 客户端 49 项 mock；T2 单元/场景测试；旧插件 19 项修复测试；旧 111 回归 | 真实 MemoraX 待验证；旧插件剩余局限；AstrBot 运行态未测；未接 LLM 抽取 |
| 现场呈现 10 | 四文件快照（可读剧本/机器报告/画像/上下文）；10 分钟分镜与 5 分钟答辩稿；20 题 Q&A；断网/无 Key 兜底 | 视频待录制；现场待演练；真实服务不可用时按 sim 兜底并明示 |

---

## 9. 提交物与复现

| 提交项 | 位置/状态 |
|---|---|
| 开源仓库 | GitHub: https://github.com/RAINJADE-2007/WhaleBot-Memory（分支 t2-optimization；提交前需 push/PR） |
| README（使用方式+初始化） | [README.md](README.md)：状态卡、快速开始、后端模式、MemoraX 配置、诚实边界、旧插件修复 |
| 10 分钟视频 | 脚本见 [docs/T2_DEMO_SCRIPT.md](docs/T2_DEMO_SCRIPT.md)；**视频文件待团队录制后补充链接** |
| 现场 Demo | 离线可运行：python -B -X utf8 demo_t2.py --backend sim；准备离线录屏兜底；快照见 docs/t2_demo_snapshot/ |
| 一页纸记忆说明卡 | [docs/T2_MEMORY_CARD.md](docs/T2_MEMORY_CARD.md)（A4 一页，可由 Markdown 导出） |
| 演示证据 | docs/t2_demo_snapshot/{t2_report.json,t2_transcript.md,t2_profile.json,t2_day7_context.txt}；artifacts/ 为临时输出（已忽略） |
| 测试与复现 | tests/（86 项）；tools/eval_t2_replay.py（12 项）；旧 111 基线；tools/check_memorax.py |
| 许可/配置 | [LICENSE](LICENSE)（MIT）；[.env.example](.env.example)；[.gitignore](.gitignore)；metadata.yaml 补 repo/T2 原型说明 |
| 改造评审/答辩 | [docs/T2_REVIEW_REPORT.md](docs/T2_REVIEW_REPORT.md)、[docs/T2_QA.md](docs/T2_QA.md)、[docs/T2_MEMORAX.md](docs/T2_MEMORAX.md) |

复现命令汇总（仓库根目录，Python 3.13；无 Key 可完成全部离线项）：

~~~bash
# T2 验收（12/12）
python -B -X utf8 tools/eval_t2_replay.py --strict

# T2 七日 Demo（sim；输出到 artifacts/t2_demo）
python -B -X utf8 demo_t2.py --backend sim

# 测试（86 项）与旧 111 回归
python -B -X utf8 -m unittest discover -s tests -v
python -B -X utf8 tools/eval_choice_context.py --strict
python -B -X utf8 tools/eval_judgment_context.py --strict
python -B -X utf8 tools/eval_shared_interests.py --strict

# MemoraX mock（非真实服务）
python -B -X utf8 tools/check_memorax.py --mock
python -B -X utf8 tools/check_memorax.py --mock --write

# 重建提交快照
python -B -X utf8 tools/build_t2_snapshot.py
~~~

---

## 10. 参考与引用

- MemoraX 黑客松赛道命题手册（22 页，v1.0，2026-12）：T2 章节（第 7-8 页）、T5（第 13-14 页）、通用评分（第 19 页）、技术接入（第 20 页）、提交要求（第 22 页）。
- MemoraX 开发者文档（v0.1.0，2026-11-06）：https://www.memoraxai.com/docs/api/zh/ —— Add / Add Status / Search；无公开 delete/update/list/get；详见 [docs/T2_MEMORAX.md](docs/T2_MEMORAX.md)。
- AstrBot >=4.17.0：旧 0.22.2 插件宿主；T2 原型不依赖 AstrBot。
- 旧 111 离线样本：docs/角色优化第*_20261213/（虚构、冻结）；旧插件审计：工作区 _whalebot_review/audit/code_review.md（不随仓库提交）。
- 本作品所有人物（阿朵、小满等）、事件、预置历史、测试样本均为**虚构**；未使用真实用户数据或真实聊天记录；未包含第三方源码/素材（如后续补充会标注来源与许可）。

---

## 附录 A：旧 55 分自评处置（已废弃）

2026-12-17 的旧 PROJECT_REPORT 包含一张 T2 主观自评表（记忆核心性 5、产品完成度 18、创新性 16、技术实现 12、现场呈现 4，合计 55；目标 93），并注明「主观估分、不能作为公开插件的实测成绩」。该表存在以下问题，因此本轮**废弃**：

1. 无实测依据；与同文「记忆核心性可能为零」「原型不在仓库」「无真实用户数据」「本次未重跑测试」矛盾；
2. 55 与「整体准备度约 60%」、目标 93 口径不一致；
3. 不能作为 T2 成绩或对外承诺。

本仓库不再保留该表作为成绩或宣传；如历史材料出现「55 分」或「目标 93」，以本说明为准：**旧 T2 内部主观估分、无实测依据、已废弃、非成绩**。

## 附录 B：测试文件与覆盖

- tests/test_t2_memory.py（10）：编解码、冷启动与六类画像、旧值替换/重放、更正、撤回不复活、身份隔离、空实现 + 控制面无正文、重启、画像上限 16 淘汰、MemoraX mock 后端。
- tests/test_t2_scenario.py（8）：12 项验收、第 1/7 天故事、诚实声明/无本地路径、撤回与空实现、产物、快照文件/元数据/无本地路径/评测。
- tests/test_t2_memorax.py（49）：MemoraX 客户端协议（Add/Status/Wait/Search、filters、错误映射、重试/超时、脱敏、配置、transport、check_memorax 工具）。
- tests/test_t2_plugin_fixes.py（19）：bind_by_nick、人物卡外层隐私、private_memory_blocks、erase_person/防重放、erase_user/erase_all、部分数据库健壮性。
- tests/_helpers.py：.test-tmp 临时目录辅助。

运行：python -B -X utf8 -m unittest discover -s tests -v。最终测试数量/结果以仓库当前实测为准。

## 附录 C：变更记录

- 2026-12-18：T2 原型落库（t2_memory.py、demo_t2.py、eval_t2_replay.py、t2_memorax.py、check_memorax.py、build_t2_snapshot.py、docs/t2_demo_snapshot、tests/）；旧插件修复（memory_erasure、删除级联、人物卡外层隐私、bind_by_nick 默认 False）；旧 111 回归复跑通过；统一改回 T2 叙事并废弃旧 55 分自评；补 LICENSE、.env.example、.gitignore、metadata 与提交文档。
