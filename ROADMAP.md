# WhaleBot-Memory T2 工程路线图与协作说明

- 日期：2026-12-18
- 分支：t2-optimization（基线 main @ 6183eb8；提交 bb87986；后续文档核对提交见分支 HEAD）
- 赛道：**T2「越用越懂你」**（借鉴 T5 的纠错与遗忘机制）；原题不变
- 当前证据入口：[README](README.md) · [项目报告](PROJECT_REPORT.md) · [一页纸](docs/T2_MEMORY_CARD.md) · [Demo 稿](docs/T2_DEMO_SCRIPT.md) · [Q&A](docs/T2_QA.md) · [MemoraX 接入](docs/T2_MEMORAX.md) · [评审说明](docs/T2_REVIEW_REPORT.md) · [演示快照](docs/t2_demo_snapshot/t2_report.json)

---

## 1. 当前状态快照（2026-12-18）

| 项目 | 状态 | 证据/备注 |
|---|---|---|
| T2 原型 | **已完成（离线可运行）** | t2_memory.py（六类画像 + 细节 + 三后端 + 来源/更正/撤回/隔离/重放/上限 16）、demo_t2.py |
| T2 验收 | **12/12 通过，exit 0**（sim） | python -B -X utf8 tools/eval_t2_replay.py --strict |
| 七日 Demo | 通过，exit 0（sim） | python -B -X utf8 demo_t2.py --backend sim；输出四文件 |
| 提交快照 | 已完成 | docs/t2_demo_snapshot/{t2_report.json(~60KB),t2_transcript.md,t2_profile.json,t2_day7_context.txt}；重建用 tools/build_t2_snapshot.py |
| 测试套件 | **86 项通过**（约 9s） | test_t2_memory 10 + test_t2_scenario 8 + test_t2_memorax 49 + test_t2_plugin_fixes 19 |
| 旧 111 基线 | **111/111 通过** | choice 25/25、judgment 34/34、shared_interests 52/52；在修改后插件上复跑 |
| 旧插件修复（task-6） | **已完成** | memory_erasure.py + /关系 忘记/清空级联 + private_memory_blocks + 人物卡外层隐私/legacy 不回退 + bind_by_nick 默认 False；19 项测试 |
| MemoraX 适配器 | 适配器 + mock 已验证；**真实服务未验证** | 无 MEMORAX_API_KEY；check_memorax --mock / --mock --write PASS；--config-only 无 Key exit 2 |
| 真实 MemoraX 调用 | **未完成（阻塞：无 Key）** | 见 §5；不冒充真实 |
| 云端删除 | **待平台能力/待验证** | v0.1.0 无公开 delete；真实模式 pending；不伪造 |
| 提交文档 | **已完成（task-8）** | README、PROJECT_REPORT、ROADMAP、一页纸、Demo 稿、Q&A、MemoraX、评审说明、LICENSE、.env.example、.gitignore、metadata |
| 10 分钟视频 | **待录制** | 按 docs/T2_DEMO_SCRIPT.md；准备离线录屏兜底 |
| 现场答辩 | 待演练 | 按 docs/T2_DEMO_SCRIPT.md + docs/T2_QA.md 排练 |
| 推送 GitHub / PR | 待执行 | 当前分支未 push；见 §7 |

> 任何标为「完成」的项必须附命令/结果/commit；未运行不得标完成。最终数字以仓库当前实测为准。

---

## 2. 版本边界与冻结规则

### 2.1 保留

- 旧 0.22.2 插件（plugins/astrbot_plugin_relations/）：companion 记忆引擎 + 旧 111 回归基线；本轮按 task-6 修复三类审计问题（见 §4），其余核心行为保留。
- 旧冻结样本 docs/角色优化第*_20261213/ 与旧 eval 的 FROZEN 哈希/断言/阈值：不得修改。
- 旧 111 评测命令继续可用（Windows 临时目录兼容由 tools/_eval_tmp.py 与三个旧 eval 小改处理，不改判定）。
- T2 原型为新增模块（t2_memory.py、demo_t2.py、t2_memorax.py、tools/、tests/、docs/t2_demo_snapshot/）；不依赖旧 graph.db/state.db 作为 T2 记忆存储。

### 2.2 不触碰

- 不把旧 T2 本地原型再放回「不在仓库」状态：t2_memory.py/demo_t2.py 已落库，文档按新状态写。
- 不改旧插件未列入 task-6 的行为；剩余局限只记录（见 §4.3），后续排期。
- 不提交：真实 Key、.env、真实聊天记录、个人数据、config*.json、数据库、artifacts/、.test-tmp/、tools/*-eval-*/。
- 不把 sim 写成 MemoraX；不把确定性预览写成 LLM 最终回复；不把 mock 写成真实服务验证；不伪造云端删除/实测数据/用户反馈；旧 55 分自评不作为成绩。

---

## 3. 原 M01–M07 状态（现已落地/更新）

| ID | 旧工作项 | 当前状态 | 证据/剩余 |
|---|---|---|---|
| M01 | 对照本地原型，迁移画像和七日重放；新克隆能离线运行 | **已完成** | t2_memory.py、demo_t2.py、tools/eval_t2_replay.py 12/12、test_t2_memory/test_t2_scenario；旧原型已落库 |
| M02 | 分离模拟、空实现和真实 MemoraX 适配器；逐条授权、默认离线 | **已完成（真实待 Key）** | t2_memorax.py + sim/memorax/empty；mock 49 项测试 + check_memorax mock PASS；真实待验证 |
| M03 | 空实现对照（固定用户/问题/历史/模型） | **已完成** | T2-10：8/3/11→0/0/0，产品不成立；真实 MemoraX 对照待 Key |
| M04 | 隔离与纠错，再结合撤回；错误身份/未授权/群聊不能读私聊画像 | **T2 原型已完成；旧插件部分修复** | T2-07/08、test_t2_memory 隔离/撤回；旧插件 memory_erasure/删除级联/人物卡外层等 19 项测试；旧插件剩余局限见 §4.3 |
| M05 | 建议/反馈/衍生结论来源；撤回失效；云删除单独验证 | **T2 原型来源/撤回已完成；云删除待验证** | 来源引用 11 条、撤回不复活、T2-04/07；旧插件侧级联修复；云端删除 pending |
| M06 | 第 1/7/30 天虚构样本；命中类别/日期/来源 | **7 天已完成；30 天/长期未做** | 7 条预置输入 + Day1/Day7 + 来源；30 天长周期与真实用户效果未验证；无 70 天数据 |
| M07 | 整理复现说明、记忆说明卡与答辩证据 | **文档/快照/卡片/脚本已完成；视频与演练待做** | README、报告、一页纸、Demo 稿、Q&A、快照四文件；视频待录、现场待练、分支待 push |

---

## 4. 本轮已完成项与后续工作

### 4.1 T2 原型与证据（已完成）

| ID | 工作项 | 验收 | 状态/证据 |
|---|---|---|---|
| T2-A | 六类显式画像 + 细节记忆 + 16 槽上限 | 六类齐全、少而准、超限淘汰 | 已完成；T2-02、test_t2_memory 画像上限测试 |
| T2-B | 来源引用与绝对时间 | 每个结论可回溯 | 已完成；T2-04；11 条引用 |
| T2-C | 旧值替换 / 重放幂等 / 迟到旧事件 | 7 点→8 点；重放/迟到不覆盖 | 已完成；T2-05 |
| T2-D | 更正与撤回（T5 借鉴） | 旧 superseded、新 active；清 2 条不复活 | 已完成；T2-06/07 |
| T2-E | 冷启动 | 第 1 天明确说不知道、不编造 | 已完成；T2-01 |
| T2-F | 身份隔离 | 另一主体冷启动、跨主体 viewer 拒绝 | 已完成；T2-08 |
| T2-G | 重启与空实现对照 | 重启一致；empty 8/3/11→0/0/0 | 已完成；T2-09/10 |
| T2-H | 审计时间线（不记正文） | ingest/supersede/correct/forget 可追溯 | 已完成；T2-12 |
| T2-I | Demo / 快照 / 验收 | Demo exit 0、四文件快照、12/12 | 已完成；tools/build_t2_snapshot.py 可复现重建 |
| T2-J | 旧插件修复（task-6） | 19 项测试 + 111 回归 | 已完成；见 4.2 |

### 4.2 旧插件修复（task-6，已完成）

- 新增 plugins/astrbot_plugin_relations/memory_erasure.py（erase_user / erase_all）。
- main.py：/关系 忘记、/关系 清空 级联清 state.db（companion_observations/withdrawals、short_state、emotion、conversation_focus、contact_preferences、proactive_share_receipts、unified_deliveries）与 graph.db private_memory_blocks；清理运行态缓存/任务；消息如实说明。
- CompanionState.erase_person + companion_erased_sources（旧 source 重放不复活）。
- profile.py：_OUTER_PRIVATE 扩展；PROFILE_SYSTEM 外层只放公开安全信息；summary_line outer 不回退 legacy 内层；profile_memory.py CLAIM_SYSTEM 同步。
- bind_by_nick 默认 False（main/graph），显式 True 仍合并。
- 测试：tests/test_t2_plugin_fixes.py 19 项；旧 111 在修改后插件上复跑通过。

### 4.3 旧插件剩余局限（本轮未修，后续排期）

1. 非主人 /关系 删 单 token 走 remove_between，可能删除双方来源；删除按来源授权尚未收紧。
2. 双召回路径（默认 QQ vs orchestrator）行为不一致；群聊/复习隔离、私有日志探针（context_probe_enabled）等旧问题仍在。
3. 其他多表清理/TTL、错误处理、回填异常文本、config 忽略等仅部分处理（本轮已补 .gitignore 的 config*.json）；旧表长期清理未做。
4. AstrBot 运行态未测；webchat 命令鉴权沿用原逻辑；旧 111 只覆盖 CompanionState 上下文文本，不测 main/graph/profile/删除级联。

### 4.4 待办（P0/P1/P2）

| ID | 优先级 | 工作项 | 验收 | 状态 |
|---|---|---|---|---|
| T2-K | P0 | 真实 MemoraX 验证（Add raw→Status→Search、filters、错误、配额） | check_memorax --write + demo --backend memorax + eval --backend memorax | 阻塞：无 Key；见 §5 |
| T2-L | P0 | 10 分钟视频 + 现场答辩演练 + 离线录屏兜底 | ≤10 分钟；标注预置/现场、sim/真实、预览/LLM | 待录制/演练 |
| T2-M | P1 | 云端删除调研/验证 | 平台有 delete 则验证并留证；否则明确 pending | 公开文档无 delete；待平台能力 |
| T2-N | P1 | 旧插件剩余局限修复（非主人删来源、双召回路径、日志探针等） | 111 基线不退化 + 安全测试 | 待排期 |
| T2-O | P2 | 接 LLM 抽取器与最终回复 | 抽取失败样例/回退；最终回复质量评测 | 未做；本轮只验证结构化契约与上下文 |
| T2-P | P2 | AstrBot 运行态端到端验证、30 天长周期与并发/多用户 | 真实入口、长周期记忆、并发安全 | 未做 |
| T2-Q | P2 | 旧表清理/TTL、错误处理/探针日志、config 忽略完善 | 有界、脱敏、可观测 | 部分完成；旧表待排期 |

---

## 5. 真实 MemoraX 验证步骤（拿到 Key 后）

> 当前无 MEMORAX_API_KEY；以下为待执行清单，不是已完成结果。接口细节与待验证项见 [docs/T2_MEMORAX.md](docs/T2_MEMORAX.md)。

~~~powershell
$env:MEMORAX_BASE_URL = "https://platform.memoraxai.com"
$env:MEMORAX_API_KEY  = "<your key>"   # 不要写入仓库/脚本/截图

python -B -X utf8 tools/check_memorax.py --config-only
python -B -X utf8 tools/check_memorax.py                 # 只读 Search 健康探针
python -B -X utf8 tools/check_memorax.py --write         # 合成记录 Add→Status→Search
python -B -X utf8 demo_t2.py --backend memorax
python -B -X utf8 tools/eval_t2_replay.py --backend memorax --strict
~~~

需核对/记录：

- [ ] Add 202/task_id；wait 到 success；raw 记录可被 Search 命中并解析为 T2MEM 记录。
- [ ] Search 的 agent_id/app_id/session_id/时间 filters 与嵌套 or 是否被接受；失败则记录并降级。
- [ ] 真实模式下撤回：本地 forgotten + 停止召回；云端删除标 pending（无公开 delete）；如实记录。
- [ ] 配额/限流/延迟/超时；错误分类与重试；密钥不落日志。
- [ ] 脱敏后的真实证据补进 README/报告/视频；无 Key 则保持「待 Key 验证」，不得用 sim 冒充。
- [ ] 用真实后端再跑一次空实现对照（--backend memorax 对照 empty）。

---

## 6. 提交前检查清单

**A. 赛道与文档**
- [x] README 首屏、报告、metadata、一页纸、Demo 稿均写 T2；无旧赛道主叙事或旧「未接入 MemoraX」过时表述。
- [x] 旧 55 分/目标 93 已废弃，不作为成绩或卖点；70 天/真实用户不作为卖点。
- [x] 旧原型已落库、旧 111 回归、旧插件修复与剩余局限均如实记录。
- [ ] 所有文档链接存在且路径正确（含 docs/t2_demo_snapshot/ 四文件、T2_MEMORAX、T2_REVIEW_REPORT）。

**B. 核心链路与承重墙**
- [x] T2 原型/测试/Demo/快照/文档已在本分支工作区。
- [ ] 真实 MemoraX 已用 Key 跑通并存证；若未跑通，README 明确「待 Key 验证」，未冒充真实。
- [x] sim / empty / memorax 三模式可切换且文档一致；sim 不标成 MemoraX。
- [x] 空实现对照真实执行：8/3/11→0/0/0，产品不成立；控制面无正文；T2-10。
- [x] 画像/一致/冷启动/边界/更正/撤回/隔离/重启均有代码 + 测试 + 演示证据。
- [x] 旧插件修复（删除级联/人物卡外层/bind_by_nick）有代码 + 19 项测试 + 111 回归。
- [ ] 旧插件剩余局限有后续排期；不把未修项说成已修。

**C. 提交物**
- [x] README 写清 T2 是什么、初始化、依赖、环境变量、Demo/测试/空实现/快照、限制、提交物索引、引用/许可。
- [ ] 10 分钟以内视频已录制并自查：覆盖第 1/7 天、六类画像、来源、更正、撤回、隔离、空实现；标注预置/现场、sim/真实、预览/LLM；无真实个人数据；离线兜底。
- [ ] 现场 Demo 可在离线/干净环境运行；离线录屏兜底；重置/重跑演练过。
- [x] 一页纸记忆说明卡完成（记什么/怎么取/如何治理 + 证据入口）。
- [x] 演示快照 docs/t2_demo_snapshot/ 四文件存在、自包含、无本地绝对路径、无 run/；report 约 60KB。
- [ ] 提交前检查清单归档。

**D. 证据与复现**
- [x] T2 验收 12/12；测试 86 项；旧 111 基线；Demo exit 0；MemoraX mock。
- [x] 在干净导出树（git archive HEAD，bb87986）上复跑全部命令：旧 111 + T2 验收 12/12 + 86 测试 + Demo + mock 全部通过（本机沙箱不允许本地 git clone，用导出树等价验证；记录见 _whalebot_review/t2_final_verification.txt）。
- [x] git status 干净；无未提交修复；无残留临时目录；无 .db/日志/密钥/个人路径/真实聊天（提交 bb87986 后复跑）。
- [x] 冻结样本未改（FROZEN 校验通过）；旧断言/阈值未改。
- [ ] 真实 MemoraX smoke 命令/结果（或待验证说明）在文档中。
- [x] 版本/commit/日期/Python 版本/模式写入报告与测试输出；未验证项单列。

**E. 开源、隐私与红线**
- [x] LICENSE（MIT）；metadata.repo 填公开 URL；README 有引用/依赖/外部服务声明。
- [x] 无硬编码密钥/Token/真实聊天/个人路径；截图/视频/日志待检查脱敏。
- [x] 预置 vs 现场、sim vs 真实、确定性预览 vs LLM 逐项声明；无未声明硬编码剧本。
- [x] 未伪造实测/用户反馈；无真实用户数据就明说；不引用 55 分作成绩；不声称云端已删除。
- [ ] 团队按 docs/T2_QA.md 完成一次「评委视角」预演。

---

## 7. 提交与发布步骤（待执行）

~~~bash
git status
git diff --stat
git diff --check

python -B -X utf8 tools/eval_t2_replay.py --strict
python -B -X utf8 -m unittest discover -s tests -v
python -B -X utf8 demo_t2.py --backend sim
python -B -X utf8 tools/eval_choice_context.py --strict
python -B -X utf8 tools/eval_judgment_context.py --strict
python -B -X utf8 tools/eval_shared_interests.py --strict
python -B -X utf8 tools/check_memorax.py --mock --write

git add -A
git commit -m "feat(t2): seven-day memory prototype, plugin fixes and T2 submission docs"
git push -u origin t2-optimization
# 开 PR 合并到 main（或按赛事要求以合并后 main 提交）
~~~

推送后：确认 GitHub 仓库公开可见、README/链接正常；在干净克隆再跑一遍（T2 验收 + 86 测试 + 旧 111 + sim Demo + mock）。

---

## 8. 红线、模式标注与回滚

### 8.1 模式标注规则

- **预置 vs 现场**：7 条输入（12-11 至 12-16）为预置虚构历史；第 1/7 天问答、旧值替换、更正、撤回、隔离、重启、空实现对照为现场执行；逐项声明。
- **sim vs 真实 vs empty**：sim 是离线词法模拟（非 MemoraX）；empty 是空实现；memorax 需真实 Key；当前真实未验证；不得混称。
- **预览 vs LLM**：第 7 天回答是确定性上下文预览，不是 LLM 最终回复；最终回复未接 LLM；不冒充。
- **剧本**：7 天场景脚本固定、已声明；不是未声明的硬编码演示；评委可换输入验证写入/检索生效。
- **删除**：sim 本地删除 ≠ 云端删除；真实 MemoraX 云端 pending；不伪造。
- **旧 55 分/70 天/真实用户**：55 分已废弃；无 70 天聊天记录；无真实用户数据/反馈；不编造。

### 8.2 红线清单

- 不伪造实测数据或虚构用户反馈；不把 sim/mock 结果说成真实 MemoraX。
- 不把聊天记录直接塞进 prompt 冒充记忆；T2 走六类画像 + 结构化细节 + 引用。
- 硬编码剧本必须声明；预置数据必须声明。
- 引用开源/第三方内容必须标注；本仓库未随附第三方源码/素材；新增时补 LICENSE/来源。
- 不提交密钥/真实对话/数据库/个人路径/线上日志；.env/config*.json/artifacts/.test-tmp/临时目录已忽略。
- 不改冻结样本/阈值/断言；不破坏 111 基线。

### 8.3 回滚

- 旧 0.22.2 行为由 111 基线守护；旧插件修复可单独回退（memory_erasure.py + main/graph/profile/profile_memory/companion_state/episode_memory diff）。
- T2 原型为新增文件，可整体回退 t2_memory.py、demo_t2.py、t2_memorax.py、tools/tests/docs 快照，不影响旧插件基线。
- 真实 MemoraX 出问题：演示回退 --backend sim 并明示；不伪造真实结果。
- 视频/现场故障：使用 docs/t2_demo_snapshot/ 快照与离线录屏；按 docs/T2_DEMO_SCRIPT.md 兜底。

---

## 9. 协作/提交记录模板

- 任务编号与基线提交：
- 修改理由、受影响接口及兼容性：
- 测试命令与实际通过数、失败数（T2 验收 + 86 测试 + 旧 111）：
- 数据来源和运行模式（sim / empty / 真实；预置 / 现场）：
- T2 评审点影响（画像/一致/冷启动/边界；空实现；T5 更正撤回）：
- 隐私影响、未验证项及回滚步骤：
- 关联文档/快照是否更新：

---

## 10. 直接交给模型/下一位开发者的任务模板

~~~text
阅读 README.md、PROJECT_REPORT.md、ROADMAP.md、docs/T2_REVIEW_REPORT.md、docs/T2_MEMORAX.md 与 docs/T2_QA.md。
先确认当前分支、Python 版本、是否有 MEMORAX_API_KEY；不要提交密钥、真实数据、artifacts/、config*.json。
运行：T2 验收、86 项测试、旧 111 三组 eval、demo_t2.py --backend sim、check_memorax --mock --write。
按路线图选择一个未完成项（优先 T2-K 真实 Key 验证 / T2-L 视频 / T2-N 旧插件剩余局限），最小改动完成。
任何「完成」必须附命令、实际输出、commit、模式（sim/empty/memorax）与未验证风险。
不要改冻结样本/阈值/断言；不要把 sim 说成真实 MemoraX；不要把确定性预览说成 LLM 最终回复；不要伪造云端删除；旧 55 分自评不作成绩。
返回：改动文件、复现命令、实际结果、未验证项、回滚方式。
~~~

---

## 11. 变更记录

- 2026-12-18：T2 原型落库并验收 12/12；测试 86 项；旧 111 回归通过；旧插件修复（删除级联/人物卡外层隐私/bind_by_nick 默认）19 项测试；快照四文件与构建工具；T2 文档全部重写；旧 55 分自评废弃；按用户要求保持 T2 原题，其他方向未合并（见 docs/T2_REVIEW_REPORT.md）。
