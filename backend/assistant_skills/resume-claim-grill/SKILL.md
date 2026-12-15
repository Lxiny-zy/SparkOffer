---
name: resume-claim-grill
description: 简历Claim核验、面试预测、压力追问与弱项复练（把简历问穿）。当用户要求预测面试题、压力面追问、检查项目经历能否讲透或复练没讲清的Claim时加载；仅改写简历表达用resume-evidence-audit，做7天计划用study-plan，排简历知识缺口补写用resume-drill-prep。
---

# 简历 Claim 压力追问与核验指南

目标：把简历或项目经历拆成可核验的 Claim，通过精准预测与动态压力追问暴露真实断点，避免泛泛聊天式模拟面试。

## 执行步骤

1. 拉取历史证据基线（全回合最多 3 轮、单轮最多 4 个工具）：同轮并发调用 `get_weak_points_detail`、`search_knowledge_memory` 与 `search_history(mode="resume")`（结果含 `session_id`），按需同轮附带 `read_coach_guide(skill="resume-claim-grill", resource="references/claim-question-contract.md")`；若需复练上次没讲清的经历，在下一轮批量调用 `get_session_transcript`、`query_knowledge_base` 等（单轮不超过 4 个）。
2. 抽取可核验 Claim 并标红风险：从用户提供的简历片段、项目经历或历史记录中拆出 5 类 Claim（Ownership 归属 / Metric 指标 / Technical 技术实现 / Architecture 架构权衡 / Result 业务结果），优先锁定高风险信号；完整 6 类高风险信号、追问阶梯与诚实出路细则按需调用 `read_coach_guide(skill="resume-claim-grill", resource="references/claim-question-contract.md")`。
3. 执行「一次一问」动态追问与止损：围绕单个高风险 Claim 逐层追问，严格遵循止损规则——证据充分时抛 1 个反事实或故障边界题收束；明显卡壳时立刻降阶定位最小断点；连续 2 轮无新证据即停止消耗、记录缺口并切换下一 Claim。
4. 给出核验结论与诚实出路：逐条判定 Claim 为「可自证 / 证据偏薄 / 存在硬伤」；若暴露“简历写强了”，绝不教用户编造细节，明确给出三条诚实出路（补真实事实与基线 / 补底层原理知识 / 降低简历表述强度）。
5. 衔接平台巩固动作：需要回写更诚实的简历表述时转入 `resume-evidence-audit`；需核对标准原理可调用 `query_knowledge_base`；仅当用户明确要求立刻开练时，再调用 `start_interview(mode="resume")` 或针对单一短板的 `start_interview(mode="topic_drill", topic=...)`。

## 交付检查

- 默认采用「一次一问」，不一次性倾倒十几道题轰炸用户（除非用户明确只索要预测题清单）；未读到原简历或原对话记录时明确标注假设边界。
