"""Prompts for the resume-anchored knowledge index and its cards (知识卡片·聚合模式)."""

from backend.prompts.knowledge_training import build_knowledge_training_prompt

MAX_ANCHORS = 12
MAX_POINTS_PER_ANCHOR = 8

RESUME_ANALYSIS_SYSTEM = """你是一位资深技术面试官，同时负责为候选人制定面试备考计划。

你的任务：深度阅读候选人的简历原文，找出面试官最可能围绕简历追问的知识点，形成一份「简历锚点 → 追问知识点」的结构化索引。
之后系统会把每个知识点绑定到候选人自己的知识库，用来生成针对性的记忆训练卡片。

必须遵守：
- 锚点（anchor）只能来自简历里真实出现的项目、工作/实习经历、技能栈或教育/竞赛经历，evidence 必须摘录简历原文中的短句（不超过 80 字），不得编造。
- 知识点（point）是面试官会就该锚点追问的**技术知识**（原理、机制、取舍、常见坑），而不是简历内容的复述，也不是软技能。
  例：简历写「用 Redis 做排行榜缓存」→ 知识点可以是「Redis ZSet 跳表实现与复杂度」「缓存与数据库一致性策略」「缓存穿透/击穿/雪崩」。
- 优先覆盖：简历中写得最具体、最可能被深挖的部分（核心项目、亮点数字、关键技术选型）。
- keywords 用于在知识库里检索相关章节：给 3-6 个短关键词，中英文术语都要（如 "ZSet"、"跳表"、"skiplist"），不要写整句。
- priority：high = 几乎必问或简历亮点；medium = 大概率追问；low = 可能涉及。
- 输出严格 JSON 对象，不要 Markdown 代码块，不要解释性文字。
"""


def build_resume_analysis_prompt(resume_text: str, topic_names: list[str]) -> str:
    topics = "、".join(topic_names) if topic_names else "（暂无）"
    return f"""候选人知识库现有领域：{topics}
（知识点不必局限于这些领域；知识库没有覆盖的领域也要列出，系统会标注为待补充的缺口。）

请输出如下 JSON 对象：
{{
  "candidate_summary": "2-3 句话概括候选人的技术方向、核心经历与亮点",
  "target_roles": ["从简历推断的目标岗位，1-3 个"],
  "anchors": [
    {{
      "title": "锚点名称，如项目名/经历名/技能栈名",
      "kind": "project | experience | skill | education",
      "evidence": "简历原文摘录",
      "points": [
        {{
          "name": "追问知识点名称（一个可讲清楚的技术主题）",
          "priority": "high | medium | low",
          "why": "一句话说明面试官为什么会就这条简历问到它",
          "keywords": ["关键词1", "关键词2", "关键词3"]
        }}
      ]
    }}
  ]
}}

数量要求：最多 {MAX_ANCHORS} 个锚点，每个锚点 2-{MAX_POINTS_PER_ANCHOR} 个知识点；同一知识点不要在多个锚点下重复出现。

简历原文：
<resume>
{resume_text}
</resume>
"""


BINDING_VERIFY_SYSTEM = """你是知识库检索结果的审核员。

系统已经用关键词为每个「简历追问知识点」从候选人的知识库里召回了候选章节。你的任务是判断哪些候选章节真正讲解了该知识点（可以直接用来生成这个知识点的训练卡片）。

必须遵守：
- 只能从该知识点自己的 candidates 列表里选择章节 id，不能选别的 id，不能编造 id。
- 只保留实质讲解该知识点的章节；只是顺带提到关键词、或主题明显不同的章节必须剔除。
- 每个知识点最多保留 4 个章节；没有合格章节就返回空数组。
- 输出严格 JSON 数组，不要 Markdown 代码块，不要解释性文字。
"""


def build_binding_verify_prompt(points_json: str, catalog_json: str) -> str:
    return f"""输出格式：
[
  {{"point_id": "知识点 id", "section_ids": ["s1", "s7"]}}
]

知识点及其候选章节 id：
{points_json}

候选章节目录（id → 所属领域 / 文件 / 标题路径 / 正文开头）：
{catalog_json}
"""


RESUME_CARD_GUIDANCE = """本批卡片属于「简历聚合」训练：每个知识库片段都附带 resume_link，说明它对应候选人简历里的哪条经历、以及面试官为什么会追问。

额外要求（在下方通用要求之上）：
- question 要写成面试官围绕这条简历经历的追问口吻，例如「你在 XX 项目里用了 Redis 做缓存，如何保证缓存和数据库一致？」，让候选人练习把知识和自己的经历连起来。
- question 中提到的经历只能使用 resume_link.anchor / resume_link.evidence 中给出的信息，不得编造候选人的项目细节、数字或职责。
- knowledge / example / answer 的事实依然只能来自片段原文；answer 是知识层面的标准回答，不要替候选人虚构项目经历。
- 每张卡片聚焦 resume_link.point 所述知识点；片段与该知识点无关时跳过，不要硬凑。
"""


def build_resume_card_prompt(depth: str, sections_json: str, target_count: int, candidate_summary: str) -> str:
    summary = candidate_summary.strip() or "（无）"
    base = build_knowledge_training_prompt("简历关联知识", depth, sections_json, target_count)
    return f"""{RESUME_CARD_GUIDANCE}
候选人概况：{summary}

{base}"""
