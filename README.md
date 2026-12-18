# WhaleBot-Memory · T2「越用越懂你」

**大肥鱼记忆模块 0.22.2 + 可复现的 T2 长期记忆原型：第 1 天冷启动，第 7 天明显更懂你。**

> **主赛道：T2「越用越懂你」**（借鉴 T5 的纠错与遗忘机制）｜MemoraX 黑客松 2026
>
> 本仓库现在包含两部分：**0.22.2 关系记忆插件**（companion 引擎，含本轮旧插件修复）与 **T2 长期记忆原型**（t2_memory.py / demo_t2.py：六类显式画像 + 细节记忆、来源引用、旧值替换、更正、撤回、跨身份隔离、七日重放、sim/memorax/empty 后端与空实现对照）。原报告里「本地原型不在仓库」「本版本未接入 MemoraX」的旧状态已更新；旧 55 分自评/目标 93 已废弃，不作为成绩。

---

## 0. 第一屏：状态卡与诚实边界

| 项目 | 当前状态 |
|---|---|
| 主赛道 | **T2「越用越懂你」**：让 AI 伙伴第 7 天明显比第 1 天更懂用户；借鉴 T5 的纠错/遗忘；原题不变 |
| 产品故事 | 虚构用户「阿朵」的 7 天学习陪伴：第 1 天冷启动 → 7 条预置输入 → 第 7 天同问「今天学什么」命中 小满 / 定积分 / 先给提示 |
| T2 原型 | 已落库：t2_memory.py（六类画像 + 细节 + 三层后端 + 控制面仅元数据）、demo_t2.py、tools/eval_t2_replay.py、tools/check_memorax.py、t2_memorax.py、tests/ |
| T2 验收 | **12/12 通过**（tools/eval_t2_replay.py --strict，sim，exit 0） |
| 闭环证据 | 第 7 天：画像 8 槽（六类齐全）/ 细节 3 条 / 引用 11 条；旧值 7 点→8 点替换；更正 23:00→22:30；撤回 day-2 清 2 条不复活；跨身份冷启动；重启回答一致；空实现 8/3/11→0/0/0 产品不成立 |
| 测试 | **86 项通过**（约 9s）：test_t2_memory 10 + test_t2_scenario 8 + test_t2_memorax 49 + test_t2_plugin_fixes 19 |
| 旧 111 回归 | **111/111 通过**（choice 25/25、judgment 34/34、shared_interests 52/52；修改后插件上复跑，exit 0） |
| 旧插件修复 | 删除/撤回级联（memory_erasure.py + /关系 忘记/清空 + private_memory_blocks）、人物卡外层隐私与 legacy 不回退、bind_by_nick 默认 False；19 项测试；旧插件剩余局限见第 6 节 |
| 真实 MemoraX | **未验证**：本会话没有 MEMORAX_API_KEY；适配器（t2_memorax.py）按官方 v0.1.0 文档实现，mock 协议测试通过；真实服务待 Key 验证 |
| 离线后端 | **sim**：本地词法模拟，仅用于离线 Demo/测试/空实现对照；**不是 MemoraX**，不代表真实语义召回质量 |
| 空实现对照 | **已执行**：同一控制面/历史，仅换 EmptyBackend → 第 7 天画像/细节/引用 8/3/11→0/0/0，回答退化为冷启动，产品不成立 |
| 数据 | 全部人物/事件/日期为虚构（阿朵、小满等）；7 条输入为预置虚构历史（12-11 至 12-16），逐项声明；无真实用户数据/真实聊天记录；无 70 天聊天记录 |
| 回答性质 | 第 7 天回答是**确定性上下文预览**，不是 LLM 最终回复；同一 context 可交给 LLM 生成最终回复（本轮未接 LLM） |
| 删除边界 | 撤回 = 本地 tombstone + 召回过滤 + 旧 source 重放不复活 + 缓存/画像失效；sim 才删除本地模拟记录；真实 MemoraX v0.1.0 无公开 delete，云端删除标 pending，**不能证明已删** |
| 旧 55 分自评 | 2026-12-17 旧 T2 报告的主观估分，**已废弃、不作为成绩**；本仓库不再以分数自评对外，只列可复现证据 |

**一句话：** 这是 T2 的「六类画像少而准 + 跨会话一致 + 冷启动成立 + 边界隐私可核验」；真实 MemoraX 服务与 LLM 最终回复不在本轮已验证范围，文档不冒充。

---

## 1. 30 秒看懂 T2 作品

**六类显式画像（少而准，上限 16 槽）+ 细节记忆（按问题检索，不塞进画像）**：

| 类别 | 阿朵的例子（预置虚构） | 来源 |
|---|---|---|
| 称呼 | 阿朵 | day-1 |
| 目标 | 12 月 16 日（周三）考高数，重点是定积分 | day-1 |
| 偏好 | 先给提示，再逐步讲解；晚上 8 点后每次 40 分钟 | day-4 / day-6（替代 day-5 的 7 点） |
| 牵挂 | 小满（室友/学习搭子） | day-2（后被撤回） |
| 进展 | 定积分换元法连续错两次；考前想再刷一套定积分 | day-3 / day-7 |
| 边界 | 23:00 后不打扰；不催促进度 → 更正为 22:30 后不打扰；周末可晚一点 | day-7 / 更正 |

- **第 1 天**（12-10）：问「今天学什么」，画像 0 槽/细节 0/引用 0，回答明确说「还没有关于你的记忆……不会凭空猜」。
- **第 7 天**（12-16）：同问「今天学什么」，命中 小满 / 定积分 / 先给提示；画像 8 槽、细节 3 条、引用 11 条；回答由画像 + 细节 + 引用组成。
- **旧值替换 / 重放**：day-5 的「晚上 7 点」被 day-6 的「晚上 8 点，每次 40 分钟」替代；重放 day-5 判为 duplicate；迟到的旧事件被跳过（不覆盖新值）。
- **更正**：把「23:00 后不打扰」更正为「22:30 后不打扰；周末可晚一点」；旧记录 superseded、新记录 active，回答改用新值。
- **撤回**：撤回 day-2（小满/周三图书馆）→ 画像 + 细节共 2 条失效、回答不再含小满、其余关键结论保留、重放被撤回原消息不复活。
- **隔离**：另一主体 t2:lizi 问同一问题得到冷启动；跨主体 viewer 直接抛 T2PermissionError。
- **重启**：重开控制面 + 模拟数据面，回答一致、引用 9 条、画像 7 槽。
- **空实现**：同一控制面/历史，仅换空后端 → 8/3/11 → 0/0/0，第 7 天退化为冷启动，产品不成立 → 记忆是承重墙。

证据：[docs/t2_demo_snapshot/t2_report.json](docs/t2_demo_snapshot/t2_report.json)、[t2_transcript.md](docs/t2_demo_snapshot/t2_transcript.md)、[t2_profile.json](docs/t2_demo_snapshot/t2_profile.json)、[t2_day7_context.txt](docs/t2_demo_snapshot/t2_day7_context.txt)。

---

## 2. 快速开始（Python 3.13，离线可运行，无需安装新依赖）

在仓库根目录执行。T2 原型只用 Python 3.13 标准库；T2 评测与 Demo 不需要 AstrBot、QQ 或网络。

### 2.1 校验 T2 验收（12 项，sim 后端）

~~~bash
python -B -X utf8 tools/eval_t2_replay.py --strict
~~~

实测（2026-12-18，本机 Python 3.13.9，无 MEMORAX_API_KEY）：

~~~json
{
  "ok": true,
  "passed": 12,
  "failed": 0,
  "total": 12,
  "backend": "sim"
}
~~~

默认输出到 artifacts/t2_eval/；加 --details 看 12 项逐条；--out 可改输出目录；--backend memorax 需要真实 Key。**最终结果以仓库当前实测为准。**

### 2.2 运行七日重放 Demo（sim）

~~~bash
python -B -X utf8 demo_t2.py --backend sim
~~~

实测 exit 0；默认输出到 artifacts/t2_demo/（t2_report.json、t2_transcript.md、t2_profile.json、t2_day7_context.txt），并打印第 1/7 天对比、更正、撤回、隔离、重启、空实现摘要。常用参数：

- --backend sim｜memorax｜auto｜empty：sim 为离线模拟；auto 在有 MEMORAX_API_KEY 时选 memorax，否则 sim；**不要用 sim 冒充真实 MemoraX**。
- --developer：打印六类画像槽位与 trace；--no-empty：跳过空实现对照（仅调试；正式演示不要跳过）；--no-restart：跳过重启验证；--json：打印完整报告 JSON；--out：ad-hoc 输出目录（默认 artifacts/t2_demo）。
- 提交快照固定为 [docs/t2_demo_snapshot/](docs/t2_demo_snapshot/) 四文件（t2_report.json 约 60KB、t2_transcript.md、t2_profile.json、t2_day7_context.txt）；**不要用 demo --out docs/t2_demo_snapshot 直接覆盖**（会带入 run/ 数据库与本地路径）。重建快照用可复现工具：

~~~bash
python -B -X utf8 tools/build_t2_snapshot.py
~~~

### 2.3 旧 0.22.2 回归基线（111/111）

~~~bash
python -B -X utf8 tools/eval_choice_context.py --strict
python -B -X utf8 tools/eval_judgment_context.py --strict
python -B -X utf8 tools/eval_shared_interests.py --strict
~~~

实测：choice 25/25、judgment 34/34、shared_interests 52/52（合计 **111/111**，均 exit 0；在修改后插件上复跑）。三组只检查提供给模型的参考上下文（含 1100 字截取），**不评估最终回复**；旧报告里的 52/52 只是 shared_interests 一组。

### 2.4 测试套件

~~~bash
python -B -X utf8 -m unittest discover -s tests -v
~~~

实测：**86 项通过**（约 9s）：

- tests/test_t2_memory.py（10）：编解码、冷启动与六类画像、旧值替换/重放、更正、撤回不复活、身份隔离、空实现 + 控制面无正文、重启、画像上限 16 淘汰、MemoraX mock 后端。
- tests/test_t2_scenario.py（8）：12 项验收、第 1/7 天对比、诚实声明与无本地路径、撤回/空实现、产物、快照文件/内容/评测。
- tests/test_t2_memorax.py（49）：MemoraX 客户端协议（Add/Status/Wait/Search、filters、错误映射、重试/超时、脱敏、配置、transport、check_memorax 工具 mock）。
- tests/test_t2_plugin_fixes.py（19）：bind_by_nick 默认 False/显式 True、人物卡外层过滤/legacy 不回退、GraphStore private_memory_blocks、CompanionState.erase_person + 防重放、memory_erasure erase_user/erase_all、缺表/缺库健壮性。
- tests/_helpers.py：临时目录辅助（.test-tmp，不使用 0o700）。

单独跑插件修复测试：python -B -X utf8 -m unittest tests.test_t2_plugin_fixes -v（19 项）。

### 2.5 MemoraX 适配器自测（mock 与真实模式）

**本地 mock（非真实服务，不联网）**：

~~~bash
python -B -X utf8 tools/check_memorax.py --mock
python -B -X utf8 tools/check_memorax.py --mock --write
~~~

实测：--mock **PASS**（只读 Search，writes=0；service=mock-local、verified_against_real_service=false）；--mock --write **PASS**（mock 上 Add 202→wait success→Search 命中，writes=1、status_calls=2、memories=1）。**两者都不证明真实 MemoraX 可用。**

**真实模式（需要 Key；本轮未验证）**：

~~~powershell
$env:MEMORAX_BASE_URL = "https://platform.memoraxai.com"
$env:MEMORAX_API_KEY  = "<your key>"   # 不要提交或打印
python -B -X utf8 tools/check_memorax.py --config-only
python -B -X utf8 tools/check_memorax.py                 # 只读 Search 健康探针
python -B -X utf8 tools/check_memorax.py --write         # 合成记录 Add→Status→Search
python -B -X utf8 demo_t2.py --backend memorax
python -B -X utf8 tools/eval_t2_replay.py --backend memorax --strict
~~~

注意：无 Key 时 --config-only 会明确失败（exit 2，本机实测）；--write 会向账户写入一条合成记录，v0.1.0 无公开 delete，可能无法经 API 删除；不要写真实个人数据。真实待验证项见 [docs/T2_MEMORAX.md](docs/T2_MEMORAX.md) 与第 5.2 节。

### 2.6 环境变量

复制 [.env.example](.env.example) 为 .env（.env 被 .gitignore 忽略；.env.example 保留）：

| 变量 | 说明 |
|---|---|
| T2_MEMORY_BACKEND | auto｜sim｜memorax｜empty；未设置时默认 auto（有 MEMORAX_API_KEY 选 memorax，否则 sim）；.env.example 示例值为 sim（离线优先） |
| MEMORAX_BASE_URL | 默认 https://platform.memoraxai.com；可指向受控测试网关 |
| MEMORAX_API_KEY | 真实模式必填；不要硬编码/提交/打印；mock 与离线 sim 不需要 |

旧 0.22.2 AstrBot 插件的独立配置（owner、可选 DeepSeek/Tavily 等）不属于 T2 离线链路；不要写入仓库或 .env.example。请勿提交真实聊天记录、数据库或密钥。

---

## 3. 记忆设计（T2 评审四点）

完整设计、字段与论证见 [docs/T2_MEMORY_CARD.md](docs/T2_MEMORY_CARD.md) 与 [PROJECT_REPORT.md](PROJECT_REPORT.md)。

### 3.1 记什么：六类画像 + 细节（少而准）

- **六类显式画像**：称呼 / 目标 / 偏好 / 牵挂 / 进展 / 边界；**上限 16 槽**；同槽位新值替代旧值；超上限按重要度/访问/时间淘汰低优先槽位（测试覆盖）。
- **画像只放少而准的稳定信息**；具体事件/原话进**细节记忆**（按问题检索，不塞进画像）。
- 每条记录带：local_id、user_id、kind（profile/detail）、category、slot、value 指纹（控制面）、来源 source_id、source_at、observed_at、status、importance、confidence、remote_id。
- 写入由显式结构化输入（profile_items / detail_items）驱动，与线上 LLM 抽取同一契约；本轮未接 LLM 抽取器。

### 3.2 数据面 / 控制面

- **数据面**（sim / MemoraX / empty）保存正文/值/细节；MemoraX 使用 mode=raw 的 [T2MEM v1] 结构化记录。
- **控制面**（本地 SQLite）只存 ID、槽位、值指纹、来源、状态、时间、remote_id 等元数据——**不存正文**（测试断言控制面无 content 列）；空实现下没有本地正文可回退。
- 来源与引用：回答中的每个结论带 [m-...] 引用，可回溯到记录、来源 ID 与绝对时间；demo 中引用 11 条，全部来自 day-1..day-7 或更正来源。

### 3.3 怎么取：冷启动 → 画像先读 → 细节按问题检索 → 带引用回答

1. 校验主体（跨主体 viewer 抛 T2PermissionError）。
2. 读六类画像（按类别排序、限额）。
3. 按问题意图检索细节（sim 为词法检索；MemoraX 为语义检索，待真实验证）。
4. 组装 context_text（数据非指令、引用索引、约束）+ 确定性回答预览。
5. 无记忆/空实现：明确说「没有关于你的记忆……不会凭空猜」，不假装了解用户。

### 3.4 跨会话一致：旧值替换、重放幂等、更正、重启

- 同槽位新值 → 旧记录 superseded；旧值不再活跃。
- 同一 source 重放 → duplicate_source=True，不重复写入、不复活。
- 旧事件换新 source 迟到 → 比当前活跃值旧则跳过（older than active value）。
- 用户更正 → 旧记录 superseded、新记录 active；回答改用新值。
- 重启 → 控制面 + 模拟数据面重开，回答、画像、引用一致。

### 3.5 边界与隐私

- 六类画像含「边界」；边界内容会进入回答约束（如 23:00 后不打扰、不催促；更正为 22:30）。
- 跨身份隔离：不同 user_id 独立；跨主体 viewer 被拒绝。
- 旧插件修复（本轮）：人物卡外层只放公开安全信息（身份/学校专业/中性风格），健康/情绪/感情/位置/边界/传闻只进内层；外层注入不回退 legacy 内层（详见第 6 节）。
- 无真实用户数据、无真实聊天记录、无密钥；敏感内容不进仓库/日志；不提交 .db/.env/config。

### 3.6 撤回、更正与云端删除（借鉴 T5）

- 撤回：本地 tombstone + 召回过滤 + 画像/细节失效 + 来源 withdrawn + 缓存/运行态清理（旧插件侧）；旧 source 重放不复活；其他关键结论保留。
- 实测：撤回 day-2 清 2 条（画像「小满」+ 细节「周三小满图书馆」）；撤回后回答不含小满；小满不再活跃；其他标记保留。
- 云端删除：MemoraX v0.1.0 公开文档只有 Add / Add Status / Search，没有 delete/update/list/get；sim 能删本地模拟记录（deleted=true），真实模式只能本地标记 forgotten 并停止召回，云端删除标 pending——**不能宣称云端已删**。

### 3.7 记忆核心性：空实现对照

同一控制面 SQLite、同一历史，仅把数据面换成 EmptyBackend（不存不返正文）：

| 指标 | 完整后端（sim） | 空实现 empty |
|---|---:|---:|
| 第 7 天画像槽位 | 8 | 0 |
| 细节 | 3 | 0 |
| 引用 | 11 | 0 |
| 命中 小满/定积分/先给提示 | 3/3 | 0/3 |
| 控制面元数据仍在 | 是 | 是 |
| 回答 | 含六类画像 + 细节 + 引用 | 「还没有关于你的记忆……不会凭空猜」 |
| 产品是否成立 | 是 | **否** |

T2 验收 T2-10 专门检查；任一失败 --strict 非零退出。真实 MemoraX 接通后需用同一对照再跑一次（--backend memorax 对比 empty）。

### 3.8 后端

| 后端 | 说明 | 状态 |
|---|---|---|
| sim | 离线词法模拟；仅用于 Demo/测试/空实现对照；不是 MemoraX | 已验证（12/12、Demo、86 测试） |
| empty | 空实现；不存/不返正文；用于承重墙对照 | 已验证（T2-10） |
| memorax | 真实 MemoraX：Add(raw)→wait Status→Search(raw, agent/app/session filters)；错误分类/超时/脱敏/重试 | 适配器 + mock 已验证；**真实服务待 Key 验证** |

---

## 4. 演示与提交物

- 演示快照：[docs/t2_demo_snapshot/t2_transcript.md](docs/t2_demo_snapshot/t2_transcript.md)（可读剧本）、[t2_report.json](docs/t2_demo_snapshot/t2_report.json)（机器可读证据）、[t2_profile.json](docs/t2_demo_snapshot/t2_profile.json)（六类画像 + 细节 + 来源）、[t2_day7_context.txt](docs/t2_demo_snapshot/t2_day7_context.txt)（提供给模型的第 7 天上下文）。
- 一页纸记忆说明卡：[docs/T2_MEMORY_CARD.md](docs/T2_MEMORY_CARD.md)。
- 10 分钟视频与现场答辩脚本：[docs/T2_DEMO_SCRIPT.md](docs/T2_DEMO_SCRIPT.md)。**视频文件由团队按脚本录制后补充链接；本仓库不伪造视频已存在。**
- 答辩 Q&A（20 题）：[docs/T2_QA.md](docs/T2_QA.md)。
- MemoraX 接入说明：[docs/T2_MEMORAX.md](docs/T2_MEMORAX.md)。
- 改造评审说明（改了什么/没改什么/旧插件局限/待办）：[docs/T2_REVIEW_REPORT.md](docs/T2_REVIEW_REPORT.md)。
- 详细进展与限制：[PROJECT_REPORT.md](PROJECT_REPORT.md)；工程计划：[ROADMAP.md](ROADMAP.md)。

**演示声明（必须在视频/现场口播）**：7 条输入为预置虚构历史（12-11 至 12-16）；现场执行为第 1/7 天问答、旧值替换、更正、撤回、隔离、重启、空实现对照；后端为 sim（不是 MemoraX）；第 7 天回答为确定性预览（不是 LLM 最终回复）；真实 MemoraX 待 Key 验证；云端删除 pending。

---

## 5. 验证结果与未验证项

### 5.1 本机实际运行（2026-12-18；Python 3.13.9；无 MEMORAX_API_KEY）

| 命令 | 结果 |
|---|---|
| tools/eval_t2_replay.py --strict | **12/12**，ok=true，exit 0（sim） |
| demo_t2.py --backend sim | exit 0；输出 t2_report.json / t2_transcript.md / t2_profile.json / t2_day7_context.txt |
| unittest discover -s tests -v | **86 项通过**（10+8+49+19；约 9s） |
| tools/eval_choice_context.py --strict | 25/25，exit 0 |
| tools/eval_judgment_context.py --strict | 34/34，exit 0 |
| tools/eval_shared_interests.py --strict | 52/52，exit 0（合计 111/111） |
| tools/check_memorax.py --mock | PASS，exit 0（只读 Search；非真实服务） |
| tools/check_memorax.py --mock --write | PASS，exit 0（mock Add→Status→Search） |
| tools/check_memorax.py --config-only（无 Key） | 预期失败，exit 2，明确提示缺 MEMORAX_API_KEY |
| 真实 MemoraX 调用 | **未运行**（无 Key） |

**最终以仓库当前实测为准**；本 README 不把历史运行当最终成绩。

### 5.2 明确未验证 / 不能声称

- **真实 MemoraX**：未用真实 Key 调用；Add mode=raw/content_type、output_mode=raw 返回形状、filters 嵌套、配额/限流/延迟、delete/update 能力均待验证；mock 只验证协议与错误路径。
- **sim 召回质量**：词法模拟不代表 MemoraX 语义召回；不能把 sim 指标当真实服务指标。
- **最终回复**：原型不调用 LLM 生成最终自然语言回复；第 7 天回答是确定性上下文预览；评测只验证上下文/画像/引用/协议。
- **云端删除**：MemoraX v0.1.0 无公开 delete；真实模式 pending，无法证明已删；sim 的 deleted=true 仅限本地模拟。
- **AstrBot 运行态**：未启动 AstrBot/QQ；旧插件修复用单元测试与 Python 直调验证；AstrBot 实际消息入口/权限流未端到端运行。
- **真实用户/长期数据**：无；全部虚构；7 天输入为预置剧本；无 70 天聊天记录；不编造用户反馈。
- **抽取与最终回复**：本轮不接 LLM 抽取器与 LLM 最终回复；显式结构化输入与确定性预览是原型契约。

---

## 6. 旧插件 0.22.2 与本轮修复

**定位**：0.22.2 关系记忆插件是「大肥鱼」companion 的关系/情绪/共同经历记忆引擎，保留 111 例离线回归基线；T2 新原型（t2_memory.py）为独立可运行模块，配合 companion 概念完成七日重放。

**本轮旧插件修复（task-6，19 项测试；详见 docs/T2_REVIEW_REPORT.md）**：

1. **删除/撤回级联**：新增 plugins/astrbot_plugin_relations/memory_erasure.py（erase_user/erase_all）；/关系 忘记 清 graph.db private_memory_blocks + state.db 的 companion_observations/withdrawals、short_state、emotion、conversation_focus、contact_preferences、proactive_share_receipts、unified_deliveries；/关系 清空 清全部个人状态（保留 life_state/world/books 等全局）；CompanionState.erase_person + companion_erased_sources 防止旧 source 重放复活；GraphStore/EpisodeMemoryMixin 清 private_memory_blocks。
2. **人物卡外层隐私**：profile.py 扩展 _OUTER_PRIVATE（健康/情绪/感情/家庭/住址位置/边界/传闻等）；PROFILE_SYSTEM 外层只放公开安全信息；summary_line(layer='outer') 不再回退 legacy 内层；render_card/sanitize_profile 兜底；profile_memory.py CLAIM_SYSTEM 同步。
3. **bind_by_nick 默认 False**：main.py 默认配置与 graph.py 默认均为 False；默认不按昵称合并孤儿节点；显式配置 True 或 /关系 绑定 仍可合并。

**旧插件剩余局限（本轮未修，如实列出）**：

- 非主人 /关系 删 单 token 走 remove_between，可能删除双方来源；删除按来源授权尚未收紧。
- 双召回路径（默认 QQ vs orchestrator）行为不一致；群聊/复习隔离、私有日志探针等旧问题仍在。
- 其他多表清理/TTL、错误处理、上下文探针日志、config 忽略等仅部分处理（本轮已补 .gitignore 的 config*.json）。
- AstrBot 运行态未测；webchat 命令鉴权沿用原逻辑；旧 111 只覆盖 CompanionState 上下文文本，不测 main/graph/profile/删除级联。

---

## 7. 仓库结构

~~~text
WhaleBot-Memory/
├── README.md                  # 本文件：T2 第一入口
├── PROJECT_REPORT.md          # T2 设计、验证、旧插件修复、限制
├── ROADMAP.md                 # M01–M07 状态、后续计划、提交清单
├── LICENSE                    # MIT
├── .env.example               # 环境变量模板（无真实 Key）
├── .gitignore                 # 忽略 .env/config/artifacts/临时目录
├── t2_memory.py               # T2 长期记忆原型（六类画像 + 细节 + 三后端 + 撤回/更正/隔离）
├── t2_memorax.py              # T2 MemoraX v0.1.0 客户端
├── demo_t2.py                 # 七日重放 Demo（Day1 vs Day7）
├── tools/
│   ├── eval_t2_replay.py      # T2 12 项验收
│   ├── build_t2_snapshot.py   # 可复现重建 docs/t2_demo_snapshot 四文件
│   ├── check_memorax.py       # MemoraX 只读/写入/mock smoke
│   └── eval_*_context.py      # 旧 111 回归基线（+ _eval_tmp.py 临时目录兼容）
├── docs/
│   ├── T2_MEMORY_CARD.md      # 一页纸：记什么/怎么取/如何治理
│   ├── T2_DEMO_SCRIPT.md      # 10 分钟视频 + 现场答辩 + 兜底
│   ├── T2_QA.md               # 20 题答辩 Q&A
│   ├── T2_MEMORAX.md          # MemoraX 接入说明与待验证清单
│   ├── T2_REVIEW_REPORT.md    # 改了什么/没改什么/旧插件局限/验证与待办
│   ├── t2_demo_snapshot/      # 四文件快照（report/transcript/profile/day7_context）
│   └── 角色优化第*_20261213/  # 旧 111 离线冻结样本（回归基线）
├── tests/                     # 86 项测试（memory/scenario/memorax/plugin_fixes）
└── plugins/astrbot_plugin_relations/  # 0.22.2 companion 引擎 + 本轮旧插件修复
~~~

---

## 8. 许可证、引用与外部服务

- 许可证：[MIT](LICENSE)，Copyright (c) 2026 WhaleBot-Memory contributors。
- MemoraX API：按官方 v0.1.0 开发者文档实现（https://www.memoraxai.com/docs/api/zh/）；接口映射、错误与待验证项见 [docs/T2_MEMORAX.md](docs/T2_MEMORAX.md)。真实服务未验证。
- AstrBot >=4.17.0：旧 0.22.2 插件宿主；T2 原型不依赖 AstrBot。
- 旧插件可选 DeepSeek Search / Tavily（世界阅读）；T2 离线演示不调用、不需要 key。
- 本作品所有人物（阿朵、小满等）、事件、预置历史、测试样本均为**虚构**；未使用真实用户数据或真实聊天记录；未包含第三方源码/素材（如后续补充会标注来源与许可）。

---

## 9. 故障排查

| 现象 | 处理 |
|---|---|
| check_memorax.py --config-only 退出 2 | 未设置 MEMORAX_API_KEY（预期）；离线演示用 --mock，或设置环境变量后重试 |
| demo --backend memorax 失败 | 先跑 check_memorax.py --config-only / --mock 定位；无 Key 时改用 --backend sim；不要伪造成功 |
| 真实模式 Search 无命中 | 检查 agent_id/app_id/session_id 过滤、raw 返回、Add 任务是否 success；当前为待验证项，记录请求 ID 后排查 |
| 快照/本地路径问题 | 重建用 tools/build_t2_snapshot.py；不要用 demo --out docs/t2_demo_snapshot 直接覆盖 |
| Windows 旧 eval 清理失败 | 确认已使用包含 tools/_eval_tmp.py 的版本；临时目录清理失败不应覆盖测试判定 |
| 测试/演示状态不干净 | Demo 每次重建 artifacts/t2_demo/run；旧 eval 用独立临时目录；不要提交 .db/.env/config.json/artifacts/ |
| 想跑真实 MemoraX | 见 2.5 与 5.2；无 Key 时诚实标「待验证」，不要把 sim 结果说成真实 |

---

## 10. 一句话总结

**T2 考的是「第 7 天是否明显比第 1 天更懂你」；我们用六类少而准的画像 + 按问题检索的细节 + 可回溯来源 + 旧值替换/更正/撤回 + 身份隔离 + 空实现对照来回答，并如实区分 sim / 真实 / 空实现、预置 / 现场、确定性预览 / LLM 最终回复。** 旧 55 分自评已废弃；旧插件修复与剩余局限、真实 MemoraX 待 Key 均已在文档写明。
