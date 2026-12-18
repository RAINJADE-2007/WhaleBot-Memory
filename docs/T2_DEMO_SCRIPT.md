# T2 演示与答辩脚本（10 分钟视频 / 现场答辩 / 兜底）

- 作品：WhaleBot-Memory · T2「越用越懂你」（大肥鱼记忆模块）
- 版本：2026-12-18；分支 t2-optimization；Python 3.13.9；**本会话无 MEMORAX_API_KEY**
- 预生成快照：[t2_transcript.md](t2_demo_snapshot/t2_transcript.md)、[t2_report.json](t2_demo_snapshot/t2_report.json)、[t2_profile.json](t2_demo_snapshot/t2_profile.json)、[t2_day7_context.txt](t2_demo_snapshot/t2_day7_context.txt)
- 配套：[一页纸](T2_MEMORY_CARD.md)、[Q&A](T2_QA.md)、[MemoraX 接入](T2_MEMORAX.md)、[评审说明](T2_REVIEW_REPORT.md)、[README](../README.md)、[PROJECT_REPORT](../PROJECT_REPORT.md)

> **录视频前先看**：本脚本是拍摄/剪辑稿；视频文件由团队按此录制后补充链接。不要用 sim 画面冒充 MemoraX，不要把确定性预览说成 LLM 最终回复，不要说云端已删除，不要引用旧 55 分自评或 70 天聊天记录。

---

## 0. 录制前准备

~~~bash
# 仓库根目录；无 Key 可完成全部离线项
python -B -X utf8 tools/eval_t2_replay.py --strict
python -B -X utf8 demo_t2.py --backend sim
python -B -X utf8 -m unittest discover -s tests -v
python -B -X utf8 tools/check_memorax.py --mock --write
python -B -X utf8 tools/eval_choice_context.py --strict
python -B -X utf8 tools/eval_judgment_context.py --strict
python -B -X utf8 tools/eval_shared_interests.py --strict
~~~

- 清空/重置：Demo 每次重建 artifacts/t2_demo/run；打开 docs/t2_demo_snapshot/ 快照或 artifacts/t2_demo/ 输出。
- 快照重建用 python -B -X utf8 tools/build_t2_snapshot.py；**不要**用 demo --out docs/t2_demo_snapshot 直接覆盖（会带入 run/ 与本地路径）。
- 准备 fallback：提前录屏/截图（Day1/Day7 对比、更正、撤回、空实现、mock 输出、12/12、86 项测试）。
- 画面检查：隐藏真实路径/用户名/任何 key；所有人物/事件为虚构。
- 完整彩排 1 次；确认 9:30 内结束（≤10:00）。

---

## 1. 10 分钟视频分镜（目标 9:00–9:30，≤10:00）

**全片必须出现**：T2 定位；六类画像少而准；第 1 天冷启动 vs 第 7 天同问；来源/引用；旧值替换/重放；更正；撤回；身份隔离；重启；空实现对照；真实/模拟区分；诚实边界。

| 时间 | 画面/操作 | 口播（建议逐字/要点） | 标注/证据 | 兜底 |
|---|---|---|---|---|
| 0:00–0:35 | 标题页 + 状态卡 | 「这是 WhaleBot-Memory 的 T2 作品：越用越懂你。产品故事是虚构用户阿朵的 7 天学习陪伴：第 1 天冷启动，第 7 天同一句『今天学什么』明显更懂她。先说明：演示用离线 sim，不是真实 MemoraX；7 条输入是预置虚构历史；第 7 天回答是确定性预览，不是 LLM 最终回复。」 | T2；sim/预置/预览声明 | 录屏已含 |
| 0:35–1:35 | 六类画像 + 16 槽上限（t2_profile.json 或一页纸） | 「我们只用六类显式画像：称呼、目标、偏好、牵挂、进展、边界；上限 16 槽，少而准。具体事件和原话进细节记忆，按问题检索，不塞进画像。」 | 画像构建；少而准 | 快照 |
| 1:35–2:40 | 第 1 天冷启动（t2_transcript 第 1 节） | 「第 1 天，阿朵问『今天学什么』：画像 0、细节 0、引用 0。回答直接说：我还没有关于你的记忆，不会凭空猜。冷启动体验成立，不假装了解。」 | 冷启动；T2-01 | 快照 |
| 2:40–4:00 | 7 条预置输入（第 2 节）+ 第 7 天同问（第 3 节） | 「7 条预置虚构输入：目标、室友小满、定积分薄弱点、先给提示、学习时段、改到 8 点、边界与考前计划。第 7 天同问：画像 8 槽覆盖六类、细节 3 条、引用 11 条；回答命中 小满、定积分、先给提示，每个结论带 [m-...] 引用。」 | **第 1 vs 第 7 天**；T2-02/03/04 | 快照 |
| 4:00–5:00 | 旧值替换 + 重放（第 5 节） | 「day-5 的『晚上 7 点』被 day-6 的『晚上 8 点，每次 40 分钟』替代；重放 day-5 判 duplicate；迟到的旧事件被跳过，不会把 7 点写回来。问几点学习，答晚上 8 点。」 | **旧值替换/重放**；T2-05 | 快照 |
| 5:00–5:55 | 更正（第 6 节） | 「阿朵更正边界：23:00 后不打扰 → 22:30 后不打扰、周末可晚一点。旧记录 superseded、新记录 active；回答改用新值，旧值不再出现。」 | **T5 借鉴：更正**；T2-06 | 快照 |
| 5:55–6:55 | 撤回（第 7 节） | 「阿朵撤回 day-2 关于小满的记忆：画像+细节共 2 条失效；回答不再含小满，其他关键结论保留；重放原消息不复活。sim 删本地模拟记录；真实 MemoraX v0.1.0 没有 delete 接口，云端删除只能 pending，不能证明已删。」 | **T5 借鉴：撤回 + 删除边界**；T2-07 | 快照 |
| 6:55–7:40 | 身份隔离 + 重启（第 8/9 节） | 「另一主体 t2:lizi 问同样问题得到冷启动、无标记；跨主体 viewer 直接拒绝。重开控制面+模拟数据面，回答一致、引用 9 条、画像 7 槽；真实 MemoraX 跨进程召回待 Key。」 | 边界；T2-08/09 | 快照 |
| 7:40–8:35 | 空实现对照（第 10 节；可切 --backend empty 或播录屏） | 「同一控制面、同一历史，只把数据面换成空实现：画像 8→0、细节 3→0、引用 11→0，第 7 天回答退化为第 1 天冷启动，产品不成立。控制面只存元数据、不存正文，所以没有本地回退。记忆是承重墙。」 | **空实现（T2-10）** | 录屏并排 |
| 8:35–9:20 | 证据页：12/12、86 测试、111、mock、未验证项 | 「本机实测：T2 验收 12/12、86 项测试、旧 111/111（只测上下文、不评最终回复）、MemoraX mock 只读与写入闭环 PASS；真实 MemoraX 未验证。没有真实用户数据；没有 70 天聊天记录；旧 55 分自评已废弃。旧插件修复了删除级联、人物卡外层隐私、bind_by_nick 默认 False，剩余局限已写明。」 | 不夸大；未验证项；提交物 | 静态证据页 |
| 9:20–9:40 | 结尾卡：仓库/快照/一页纸 | 「仓库：github.com/RAINJADE-2007/WhaleBot-Memory（t2-optimization）；一页纸 docs/T2_MEMORY_CARD.md；快照 docs/t2_demo_snapshot/；欢迎用不同输入验证。」 | 链接 | 结束卡 |

### 剪辑/录制注意

- 字幕持续标注：**【预置 · 虚构】/【现场】/【sim 模拟，非 MemoraX】/【确定性预览，非 LLM 最终回复】**。
- 空实现片段必须展示同一场景切换或真实录屏对比，不能用完整版替代。
- 如后续拿到 Key 并跑通真实 MemoraX：在 8:35 段加入真实运行录屏（脱敏），标注「真实 MemoraX 运行」；仍保留 sim 对照与未验证项。
- 不展示真实 key/env 值、个人路径、真实账号/聊天；不使用「真实用户」表述。

---

## 2. 现场答辩稿（8 分钟版）

| 时间 | 内容 | 要点 |
|---|---|---|
| 0:00–0:45 | 开场与边界 | T2 原题不变；阿朵 7 天学习陪伴；sim/预置/预览；真实 MemoraX 待 Key；旧 55 分废弃。 |
| 0:45–1:45 | 六类画像 + 少而准 | 称呼/目标/偏好/牵挂/进展/边界；上限 16；细节不进画像；来源与引用。 |
| 1:45–3:45 | 现场 Demo：Day1 → 7 输入 → Day7 → 旧值替换 | 运行 demo_t2.py --backend sim 或播快照/录屏；展示 0→8 槽、0→3 细节、0→11 引用、三标记；旧 7 点→8 点、重放/迟到不覆盖。 |
| 3:45–4:45 | 更正 + 撤回 | 23:00→22:30；day-2 清 2 条不复活；sim 删除 vs 真实云删除 pending。 |
| 4:45–5:45 | 隔离 + 重启 + 空实现 | t2:lizi 冷启动、viewer 拒绝；重启一致；empty 8/3/11→0/0/0 产品不成立。 |
| 5:45–6:30 | 旧插件修复与剩余局限 | 删除级联/人物卡外层/bind_by_nick 默认 + 19 测试；剩余：非主人删来源、双召回路径、探针/日志、AstrBot 未测。 |
| 6:30–7:20 | 测试与真实/未验证 | 12/12、86 测试、111 基线、mock PASS、真实未验证、云删除 pending、无真实用户。 |
| 7:20–8:00 | 提交物与收尾 | 仓库/一页纸/快照/报告/Q&A；欢迎提问；Q&A 见 docs/T2_QA.md。 |

### 3 分钟极简版

- 30 秒：T2 定位 + sim/预置/预览/真实未验证。
- 45 秒：六类画像 + 16 槽 + 细节分离。
- 60 秒：Day1 冷启动 → Day7 同问（8/3/11、三标记）→ 旧值替换。
- 30 秒：更正/撤回/隔离 + 空实现。
- 15 秒：旧插件修复/剩余局限 + 提交物。

---

## 3. 现场动作与命令

~~~bash
python -B -X utf8 tools/eval_t2_replay.py --strict          # 12/12
python -B -X utf8 demo_t2.py --backend sim                  # Day1/Day7 + 更正/撤回/隔离/重启/空实现
python -B -X utf8 demo_t2.py --backend sim --developer      # 六类画像槽位 + trace
python -B -X utf8 -m unittest discover -s tests -v          # 86 项
python -B -X utf8 tools/check_memorax.py --mock --write     # mock 闭环（非真实）
python -B -X utf8 tools/eval_choice_context.py --strict     # 旧 111 之一
python -B -X utf8 tools/eval_judgment_context.py --strict
python -B -X utf8 tools/eval_shared_interests.py --strict
~~~

打开快照：docs/t2_demo_snapshot/t2_transcript.md / t2_report.json / t2_profile.json / t2_day7_context.txt；或 artifacts/t2_demo/ 下重新生成的输出。

---

## 4. 兜底方案（断网 / 无 Key / 现场故障）

1. **断网或真实服务不可用**：立刻用 --backend sim，口播「现在是离线模拟，不是真实 MemoraX」；展示预录真实运行（若有）或空实现对照录屏；不伪造成功。
2. **没 Key（当前状态）**：始终 sim；展示 check_memorax --mock 的 PASS 与 --config-only 失败输出；明确「适配器 + mock 已实现，真实服务待 Key 验证」。
3. **Demo 生成失败**：直接打开 docs/t2_demo_snapshot/ 四文件；说明快照为预生成。
4. **机器环境异常**：使用离线录屏 + 静态证据页（12/12、86 测试、111、Day1/Day7 数字、empty 表、更正/撤回）；保证 10 分钟内讲完。
5. **评委要求现场换输入**：说明演示脚本可复现、7 条输入为预置；可现场写入一条新事实（如新的学习时段）后重新提问，展示来源/引用/旧值替换；若只是模板预览，说明模板用于上下文预览。
6. **评委要求现场跑空实现**：用已备命令/环境（--backend empty 或 eval T2-10）30 秒内展示；时间不够则播已录对照。

---

## 5. 必须说 / 不能说

**必须说**

- 「T2 作品，原题不变；7 条输入是预置虚构历史，不是真实用户数据。」
- 「当前演示是 sim 离线模拟，不是真实 MemoraX；真实服务待 Key 验证。」
- 「第 7 天回答是确定性上下文预览，不是 LLM 最终回复。」
- 「空实现下画像/细节/引用 8/3/11→0/0/0，第 7 天退化为冷启动，产品不成立。」
- 「撤回是本地失效 + 不再召回 + 重放不复活；MemoraX v0.1.0 无公开 delete，云端删除 pending，不能证明已删。」
- 「旧 55 分自评已废弃；无 70 天聊天记录；无真实用户数据。」
- 「旧插件修复了删除级联/人物卡外层/bind_by_nick 默认；剩余局限已写明。」

**不能说**

- 「我们已接入真实 MemoraX」「sim 就是 MemoraX」「mock 通过等于线上可用」
- 「这是 LLM 生成的最终回复」「三个 Agent 自主推理」（T2 单用户；本轮不接 LLM）
- 「云端已经删了」「本地删了等于云端删了」
- 「空实现下也能用」
- 「我们 55 分 / 目标 93」「有 70 天真实聊天记录」「阿朵是真实用户」
- 「111 全过说明 T2 没问题」「旧插件问题都修好了」

---

## 6. 录制/答辩自检

- [ ] 时长：视频 ≤10:00（目标 9:30）；现场 8 分钟版 ≤8:00。
- [ ] T2 四点均出现：画像少而准、跨会话一致、冷启动、边界隐私。
- [ ] 第 1 天 vs 第 7 天同问对比出现（0→8、0→3、0→11、三标记）。
- [ ] 空实现对照出现，且明确「同一控制面/历史/仅换后端」。
- [ ] 预置/现场、sim/真实/empty、预览/LLM 逐项标注。
- [ ] 真实 MemoraX 状态如实；云删除/旧 55 分/70 天/真实用户 表述正确。
- [ ] 画面无 key、真实路径、个人数据、真实聊天。
- [ ] fallback 录屏可播放；快照可离线打开；演示可重跑。
- [ ] 评委可换输入验证；回答确实来自画像+细节+引用。
- [ ] 结尾给出仓库/一页纸/快照链接。

> 完整问答口径见 [docs/T2_QA.md](T2_QA.md)；一页纸见 [docs/T2_MEMORY_CARD.md](T2_MEMORY_CARD.md)。
