# 大肥鱼 · WhaleBot Memory

大肥鱼角色 0.22.2 的关系记忆插件脱敏快照。区分双方的偏好、共同讨论和共同喜好，保留建议与试用反馈之间的联系，支持话题暂停、更正和撤回。

## 离线复现

在仓库根目录用 Python 3.13 运行以下命令。测试使用 docs 下的虚构事件，无需在线账号。

    python -B -X utf8 tools/eval_choice_context.py --strict
    python -B -X utf8 tools/eval_judgment_context.py --strict
    python -B -X utf8 tools/eval_shared_interests.py --strict

测试检查提供给模型的上下文，不评估最终回复。插件源码在 plugins/astrbot_plugin_relations 下。主人身份已改为占位符，部署前需配置真实身份并复核访问权限。请勿提交个人数据或密钥。

本版本未接入 MemoraX，不包含线上数据库、桌宠素材、小窗和语音服务。
