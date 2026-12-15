---
name: weak-point-diagnosis
description: 深度诊断薄弱点与反复丢分的根本原因。当用户追问某领域为何提分慢、卡在瓶颈、想知道具体错在哪或要求穿透历史记录做复盘分析时加载。
---

# 薄弱点根因诊断指南

目标：从分数波动穿透到具体失分机制，用真实记录证据支撑诊断，绝不凭印象下结论。

## 执行步骤

1. 并发拉取纵向证据（全回合最多 3 轮、单轮最多 4 个工具）：同轮并发调用 `get_weak_points_detail`（必要时传 `include_improved=true` 对照已攻克项）、`get_score_trends`、`search_history`（结果含 `session_id`）与 `search_knowledge_memory`，锁定反复丢分的领域与典型低分会话。
2. 下一轮并发穿透关键会话（合计不超过 4 个工具）：针对 1–2 场最具代表性的低分会话调用 `get_session_detail`，需要核对原问答追问时同轮附带 `get_session_transcript`，必要时同轮合并 `query_knowledge_base` 或按需参考细则调用，确保全程不超出 3 轮上限。
3. 根因分型归类：将失分归因到具体层级（概念盲区、原理断层、工程权衡缺失、表达失序或高压追问失稳）；如需完整排查量表与话术信号对照，再按需调用 `read_coach_guide(skill="weak-point-diagnosis", resource="references/root-cause-checklist.md")`。
4. 给出靶向纠偏动作：为每类根因匹配 1 条可验证的改写练习（如调用 `query_knowledge_base` 核对标准原理、重写收藏题回答骨架或开展定向专项训练），替代空泛的“多复习”。
5. 输出证据与未检查声明：先给核心诊断结论并引用已核对的日期/领域/表现，末尾明确列出未抽检的历史会话、缺失对话记录或尚未验证的假设。

## 交付检查

- 区分“反复失分的系统短板”与“单次偶发发挥波动”，未展开原文的会话不得宣称已确认错因。
