# T2 改造评审说明：改了什么、没改什么、旧插件局限与待办

| 项目 | 内容 |
|---|---|
| 评审对象 | WhaleBot-Memory（分支 t2-optimization；基线 main @ 6183eb8；提交 bb87986） |
| 赛道 | **T2「越用越懂你」**（借鉴 T5 纠错/遗忘）；原题不变 |
| 日期 | 2026-12-18 |
| 结论 | 旧 0.22.2 插件保留并修复三类审计问题；T2 长期记忆原型已落库并可复现（12 项验收、86 项测试、旧 111 回归通过）；文档/快照/演示材料已补齐；真实 MemoraX 未验证；旧插件仍有剩余局限，已如实列出 |
| 真实 MemoraX | **未验证**：无 MEMORAX_API_KEY；适配器 + mock 通过；真实待 Key |
| T7 说明 | 曾评估 T7 方向并形成独立改造，但按用户要求**未改题**；T7 代码/文档仅在 t7-agent-mesh 分支，未合并到本 T2 分支，不作为 T2 证据 |

---

## 1. 背景与结论

用户澄清：**题目不改，按 T2「越用越懂你」做优化**；T7 方向不合并。改造前仓库状态：

- 旧 README/PROJECT_REPORT 自述 T2，但写「本地比赛原型不在仓库」「本版本未接入 MemoraX」；旧 55 分自评与目标 93 无实测依据；旧报告只写 52/52（shared 一组），未写三组合计 111/111。
- 旧插件有代码审计发现的 P0/P1：删除级联不完整、人物卡外层隐私边界与 legacy 回退、bind_by_nick 默认按昵称合并、双召回路径、日志/探针、多表清理等。
- 仓库没有可运行的 T2 原型、T2 验收、快照与提交文档。

本轮完成：**T2 原型落库 + 旧插件三类修复 + 测试/验收/快照 + T2 文档重写**；旧 111 回归保持通过；T7 未改题、未合并。旧 55 分自评已废弃，不作为成绩。

---

## 2. 改了什么

### 2.1 新增 T2 原型与证据

| 文件 | 作用 |
|---|---|
| t2_memory.py | T2 长期记忆原型：六类显式画像（称呼/目标/偏好/牵挂/进展/边界，上限 16 槽）+ 细节记忆；数据面 sim/memorax/empty、控制面只存元数据；来源引用；身份隔离；旧值替换；重放幂等；迟到旧事件跳过；更正；撤回；重启；审计时间线 |
| t2_memorax.py | T2 版 MemoraX v0.1.0 客户端（Add raw→Status→Search、filters、错误/超时/脱敏） |
| demo_t2.py | 7 天重放 Demo：Day1 冷启动 → 7 条预置输入 → Day7 同问 → 旧值替换/重放 → 更正 → 撤回 → 隔离 → 重启 → 空实现；输出四文件 |
| tools/eval_t2_replay.py | T2 12 项验收（--strict / --details / --backend） |
| tools/check_memorax.py | MemoraX 最小 smoke（只读 Search；--config-only；--write；--mock） |
| tools/build_t2_snapshot.py | 可复现重建 docs/t2_demo_snapshot 四文件（临时运行在 artifacts/，规范化 artifacts 路径，不产生 run/） |
| docs/t2_demo_snapshot/ | 四文件快照：t2_report.json（约 60KB）、t2_transcript.md、t2_profile.json、t2_day7_context.txt |
| tests/ | 86 项：test_t2_memory 10 + test_t2_scenario 8 + test_t2_memorax 49 + test_t2_plugin_fixes 19；tests/_helpers.py |
| docs/T2_MEMORY_CARD.md、T2_DEMO_SCRIPT.md、T2_QA.md、T2_MEMORAX.md、T2_REVIEW_REPORT.md | 一页纸、Demo 稿、Q&A、MemoraX 接入说明、本评审说明 |
| README.md、PROJECT_REPORT.md、ROADMAP.md | 统一按 T2 新状态重写；旧口径更新；旧 55 分自评废弃 |
| LICENSE、.env.example、.gitignore、metadata.yaml | MIT；环境变量模板；忽略 .env/config/artifacts/临时目录；repo/T2 说明；版本保持 0.22.2 |

### 2.2 旧插件修复（task-6；详见 §4）

- 删除/撤回级联：新增 memory_erasure.py（erase_user/erase_all）；/关系 忘记、/关系 清空 清 graph.db private_memory_blocks + state.db 个人状态；CompanionState.erase_person + companion_erased_sources；GraphStore/EpisodeMemoryMixin 清 private_memory_blocks。
- 人物卡外层隐私：profile.py 扩展 _OUTER_PRIVATE、PROFILE_SYSTEM 外层只放公开安全信息、summary_line outer 不回退 legacy 内层；profile_memory.py CLAIM_SYSTEM 同步；render_card/sanitize_profile 兜底。
- bind_by_nick 默认 False（main/graph），显式 True 仍可合并。
- 测试：tests/test_t2_plugin_fixes.py 19 项；旧 111 在修改后插件上复跑通过。

### 2.3 旧评测 Windows 临时目录兼容

- tools/_eval_tmp.py + 三个旧 eval 小改：默认权限临时目录 + best-effort 清理；不改冻结样本/阈值/断言。旧 111 在当前分支复跑 25/34/52 通过。

---

## 3. 没改什么（边界）

- **旧插件核心**：除 task-6 三类修复外，不重写旧插件；旧 graph.db/state.db 仍保留给 companion 引擎使用；T2 原型不依赖它们作为记忆存储。
- **旧 111 冻结样本/阈值/断言**：未修改；docs/角色优化第*_20261213/ 保持冻结。
- **T7**：未合并；T7 代码/文档仅在 t7-agent-mesh 分支；本 T2 分支不包含 T7 的 13 项验收、T7 快照或 T7 文档作为证据。
- **LLM 抽取与最终回复**：未接；T2 原型用显式结构化输入 + 确定性上下文预览；与线上契约一致但不冒充。
- **真实 MemoraX**：未调用；无 Key；不冒充真实验证。
- **云端删除**：未实现/未验证；v0.1.0 无公开 delete；真实模式 pending；不声称已删。
- **AstrBot 运行态**：未启动 AstrBot/QQ/webchat；旧插件修复用单元测试与 Python 直调验证，未端到端跑消息入口。
- **旧插件未修项**：见 §4.3；不把未修项说成已修。

---

## 4. 旧插件审计：修了什么 / 还剩什么

### 4.1 已修复（19 项测试 + 111 回归）

| 问题 | 修复 | 测试覆盖 |
|---|---|---|
| /关系 忘记、/关系 清空 级联不完整；state.db 观察/情绪/短期状态/投递等残留；private_memory_blocks 未清 | 新增 memory_erasure.py（erase_user/erase_all，带表存在性判断/计数/部分库健壮性）；main.py 传 umo 并调用；清 state.db 个人表 + graph.db private_memory_blocks；清运行态缓存/任务；消息如实说明 | test_t2_plugin_fixes：MemoryErasure / CompanionErase / GraphPrivateBlock / EraseAll / PartialDatabase 相关用例 |
| CompanionState 整人清除后旧 source 可能重放复活 | erase_person 清 observations/withdrawals，同时写 companion_erased_sources 墓碑；observe 检查墓碑；新 source 正常接收 | test_erase_person_clears_rows_and_blocks_old_source_replay、paired webchat 用例 |
| 人物卡外层允许健康/情绪/感情/位置/边界/传闻；legacy 内层经 summary_line 回退成 outer | _OUTER_PRIVATE 扩展；PROFILE_SYSTEM 外层只放公开安全信息；summary_line outer 不回退；render_card/sanitize_profile 过滤；CLAIM_SYSTEM 同步 | filter_outer、prompts、summary_line、sanitize、render_card 等用例 |
| bind_by_nick=True 按昵称合并孤儿节点 | main/graph 默认 False；默认不合并；显式 True 才合并 | main 默认、默认不合并、显式 True 合并用例 |

### 4.2 验证

- tests/test_t2_plugin_fixes.py：19 项通过。
- 旧 111：choice 25/25、judgment 34/34、shared_interests 52/52（exit 0）。
- 全量测试：86 项通过（10+8+49+19，约 9s）。

### 4.3 剩余局限（本轮未修；后续排期）

1. 非主人 /关系 删 单 token 走 remove_between，可能删除双方来源；删除按来源授权尚未收紧。
2. 双召回路径（默认 QQ vs orchestrator）行为不一致；群聊/复习隔离、私有上下文探针（context_probe_enabled）等旧问题仍在。
3. 其他多表清理/TTL、错误处理、回填异常文本等仅部分处理；旧表长期清理未做（本轮已补 .gitignore 的 config*.json）。
4. AstrBot 运行态未测；webchat 命令鉴权沿用原逻辑。
5. 旧 111 只覆盖 CompanionState 上下文文本，不测 main/graph/profile/删除级联/真实 MemoraX；新增 19 项覆盖本次修复，但非全量旧插件测试。

---

## 5. T7 说明（一句）

曾评估 T7 方向并形成独立改造，但用户明确题目不改、按 T2 做优化；**T7 代码与文档仅在 t7-agent-mesh 分支，未合并到本 T2 分支，也不作为 T2 证据**；本分支的验收、测试、快照与文档全部围绕 T2。

---

## 6. 验证结果（本机 2026-12-18，Python 3.13.9，无 Key）

| 命令 | 结果 |
|---|---|
| tools/eval_t2_replay.py --strict | **12/12**，ok=true，exit 0（sim） |
| demo_t2.py --backend sim | exit 0；Day1 0/0/0 → Day7 8/3/11；三标记命中；更正/撤回/隔离/重启/空实现 |
| unittest discover -s tests -v | **86 项通过**（10+8+49+19；约 9s） |
| tools/eval_choice_context.py --strict | 25/25，exit 0 |
| tools/eval_judgment_context.py --strict | 34/34，exit 0 |
| tools/eval_shared_interests.py --strict | 52/52，exit 0（合计 111/111） |
| tools/check_memorax.py --mock / --mock --write | PASS，exit 0（mock-local，非真实服务） |
| tools/check_memorax.py --config-only（无 Key） | 预期失败，exit 2 |
| 真实 MemoraX 调用 | **未运行**（无 Key） |
| 干净导出树复跑（git archive HEAD，bb87986） | 86 测试、T2 验收 12/12、旧基线 25/34/52、Demo exit 0、mock PASS；无 run/与旧残留 |

---

## 7. 诚实边界、未验证与风险

- 真实 MemoraX 未验证（raw 返回、filters 嵌套、配额/延迟、delete/update）；sim 是词法模拟；mock 只验证协议。
- 第 7 天回答是确定性上下文预览，不是 LLM 最终回复；未接 LLM 抽取器与最终回复。
- 云端删除 pending，不能证明已删；sim 的 deleted=true 仅限本地模拟。
- 7 条输入为预置虚构历史；全部人物/事件虚构；无真实用户数据；无 70 天聊天记录；旧 55 分自评已废弃。
- AstrBot 运行态未测；旧插件剩余局限见 §4.3；T7 未合并。
- 单一用户、7 天、学习陪伴场景；不宣称任意场景泛化；30 天/长期效果未做。

---

## 8. 提交前待办

1. 拿 Key 跑真实 MemoraX：check_memorax --config-only / 只读 / --write；demo_t2.py --backend memorax；eval_t2_replay.py --backend memorax --strict；把脱敏结果补进文档/视频；拿不到就保持待 Key。
2. 录制 ≤10 分钟视频（按 docs/T2_DEMO_SCRIPT.md）；现场答辩演练；离线录屏兜底。
3. 分支 push 并开 PR（t2-optimization → main；本地提交 bb87986）；确认仓库公开可见、README 与链接正常。注意：本机沙箱不允许本地 git clone，已用 git archive 导出 HEAD 到全新目录复跑通过（86 测试、T2 验收 12/12、旧 111、Demo、mock）；push 后可在 GitHub 真正 clone 复跑一次。
4. ~~干净克隆复跑~~ 已用干净导出树完成（见 §6）；push 后再在 GitHub clone 复核一次。
5. 后续排期：旧插件剩余局限（非主人删除来源、双召回路径、探针日志、旧表清理）、AstrBot 运行态、LLM 抽取/最终回复、30 天长周期。
6. 旧 55 分自评不再引用；对外只用实测与明确标注的未验证项。

---

## 9. 证据索引

- 代码：t2_memory.py、t2_memorax.py、demo_t2.py、plugins/astrbot_plugin_relations/memory_erasure.py；插件 diff（main.py、graph.py、companion_state.py、episode_memory.py、profile.py、profile_memory.py）。
- 工具：tools/eval_t2_replay.py、tools/build_t2_snapshot.py、tools/check_memorax.py、tools/_eval_tmp.py、旧 eval。
- 测试：tests/test_t2_memory.py、test_t2_scenario.py、test_t2_memorax.py、test_t2_plugin_fixes.py。
- 快照：docs/t2_demo_snapshot/ 四文件。
- 文档：README.md、PROJECT_REPORT.md、ROADMAP.md、docs/T2_MEMORY_CARD.md、T2_DEMO_SCRIPT.md、T2_QA.md、T2_MEMORAX.md、T2_REVIEW_REPORT.md。
- 历史/审计：旧 111 样本 docs/角色优化第*_20261213/；工作区 _whalebot_review/audit/code_review.md（不随仓库提交）；T7 分支 t7-agent-mesh（未合并）。
