---
name: jd-evidence-match
description: 对照目标JD与简历/画像证据做岗位匹配分析与投递决策。当用户提供JD并问匹不匹配、值不值得投、硬性门槛或差距矩阵时加载；仅改写简历bullet用resume-evidence-audit，压力追问用resume-claim-grill，多Offer对比用offer-decision。
---

# JD 要求—证据匹配与投递决策指南

目标：基于目标 JD 与用户可核验的简历/画像证据做诚实的岗位匹配判断，严禁输出伪精确百分比匹配分。

## 执行步骤

1. 收集用户侧真实证据（全回合最多 3 轮、单轮最多 4 个工具）：同轮并发调用 `get_full_profile`、`get_weak_points_detail`、`list_topics` 与 `search_knowledge_memory`（围绕 JD 核心技术关键词检索），并与用户提供的简历或项目片段合并为证据池；缺失完整简历或 JD 原文时明确注明。
2. 拆解 JD 并单列硬性门槛：将 JD 拆为「硬性门槛」「核心必备要求」「加分项」三层；**硬性门槛（学历/届别/年限/必备语言方向/到岗要求等）必须独立置顶展示，绝不被加分项或潜力抵消**。
3. 生成 5 档「要求—证据矩阵」：逐条比对 JD 要求与用户证据，严格判定为 `已匹配` / `表达缺口` / `证据不足` / `真实缺口` / `待确认`；若需完整五档判定细则、投递结论标准与工具映射，与后续 `query_knowledge_base` 或 `start_interview` 合并在剩余轮次内并发调用 `read_coach_guide(skill="jd-evidence-match", resource="references/evidence-matrix.md")`（单轮不超过 4 个）。
4. 给出定性投递结论：严禁输出“匹配度 78%”这类伪精确百分比，改为给出四档投递结论之一（`建议投递` / `补充材料后投递` / `谨慎投递` / `暂不建议投递`），并写明关键支撑与风险点。
5. 将各类差距映射到下一步动作：`表达缺口` 转 `resume-evidence-audit` 改写简历；`证据不足` 列出待用户核实清单；`真实缺口` 优先用 `query_knowledge_base` 核对已启用领域核心知识，仅在用户明确要求立刻开练时再调用 `start_interview(mode="job_prep")` 或 `start_interview(mode="topic_drill", topic=...)`。

## 交付检查

- 不输出伪精确百分比分；未核实的硬性门槛一律标为 `待确认` 而非默认通过，不替用户脑补未提供的经历。
