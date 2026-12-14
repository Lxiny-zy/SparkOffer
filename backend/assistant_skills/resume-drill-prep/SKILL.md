---
name: resume-drill-prep
description: 针对简历项目经历与知识缺口制定定向面试准备方案。当用户准备简历深挖、排查简历薄弱点、补齐简历补充知识或打算开始简历模拟面试时加载。
---

# 简历深挖与缺口演练指南

目标：将用户的简历项目与知识盲区转化为可验证、抗追问的演练顺序与补写动作。

## 执行步骤

1. 摸清简历训练基线：并发调用 `get_full_profile`、`search_history(mode="resume")`、`get_weak_points_detail` 与 `list_topics`，重点确认 `resume_gaps`（简历补充知识）及核心技术领域的启用状态。
2. 定位项目缺口与已有笔记：调用 `search_knowledge_memory` 检索历史简历面试中的高频失分追问；若已存在 `resume_gaps` 主题，可用 `query_knowledge_base(topic="resume_gaps", query=...)` 核对已补写笔记是否覆盖短板。
3. 按风险划分演练优先级：优先处理核心项目架构选型、量化指标依据与高频深挖底层原理；如需缺口分级量表与项目深挖自检清单，再按需调用 `read_coach_guide(skill="resume-drill-prep", resource="references/gap-priority.md")`。
4. 匹配平台演练动作：对知识库未覆盖的简历点，引导用户在 `/knowledge-training` 通过简历聚合卡片补写到 `resume_gaps`；若用户明确确认立刻开练，再按需调用 `start_interview(mode="resume")` 或针对单项原理的 `start_interview(mode="topic_drill", topic=...)`。
5. 交代证据与未核查信息：清楚区分哪些结论来自历史简历面记录或 `resume_gaps` 笔记，哪些项目细节因未直接看到完整简历原文或尚无简历面历史而需用户补充确认。

## 交付检查

- 准备阶段不擅自替用户发起面试；仅引用工具真实返回的记录与补充笔记，不脑补简历未出现的数据指标。
