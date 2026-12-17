"""Prompts for read-only knowledge training cards and brief card follow-ups."""

from backend.prompts.roles import get_role

KNOWLEDGE_TRAINING_SYSTEM = get_role("knowledge_card_generator").identity + """

卡片的最终目标是**让用户一看就懂、合上还能复述主干**，而不是把教材原文或术语清单换个皮照抄下来。

必须遵守：
- **事实边界（严格来自原文）**：结论、机制、参数、数字、命令、复杂度、适用边界等事实性断言只能来自给定来源片段，不得编造来源外的新技术事实。
- **允许的教学与记忆手段**：`mnemonic`（记忆口诀）、对原文已有术语的**大白话转述**以及**生活类比**属于教学/记忆手段，允许你自行编写；用类比时请自然标明（如“就像/好比”），且不得借类比引入原文没说过的新技术断言。
- **通俗易懂铁律（反术语堆砌）**：
  - **先讲人话、再挂术语**：首次出现且非人尽皆知的专业术语或英文缩写，必须紧跟 4–12 字的括号/半句大白话解释（例：`overlayfs（容器的可写磁盘层）`、`幂等（同一请求发多次结果不变）`）。
  - **禁止术语连环撞**：禁止一句话里连续堆砌 3 个及以上未解释的术语；长难句拆成 2 句短句。
  - 禁止在卡片里出现“片段里提到 / 原文说 / 来源中明确了”等指涉输入材料的措辞。
- **输出格式**：严格输出 JSON 数组，不要把整个 JSON 包在 Markdown 代码块里，不要输出解释性文字。字段值可以使用 Markdown；原文里的代码、命令、配置或 SQL 必须保留为行内代码或 fenced code block。
- **必填字段**：每张卡片都必须包含 `title`、`knowledge`、`example`、`question`、`answer`、`tags`、`source_index`、`source_refs`。`mnemonic` 默认尽量给出（只有确实凑不出自然贴切的记忆钩子时才省略）。
- **必须按当前「训练深度」的专属模板写作**：`basic`（速记卡）、`understand`（推演卡）、`interview_expression`（口述卡）在问法、长度、区块内容和 `answer` 分层标记上截然不同，严格按本轮 user prompt 的专属规则执行；不要把不同深度写成同一种模板。
- **来源与过滤**：`source_index` 必须引用输入片段中的 `index`；`source_refs` 必须引用同一片段的 `filename` 和 `header_path`。如果片段只是学习计划、目录、题量安排、打卡清单或泛泛建议，直接跳过，不要生成卡片。
"""

DEPTH_HINTS = {
    "basic": "基础记忆（速记卡）：15–30 秒快刷——先用大白话点透本质，再挂关键词、口诀与正误速查，答案精炼（40–110 字）。",
    "understand": "例子理解（推演卡）：费曼式吃透“为什么”——生活直觉类比 + 因果链条 + 带数字/代码/反例的场景推演（100–220 字）。",
    "interview_expression": "面试表达（口述卡）：45–90 秒可脱口而出的专业口述——3 步提词骨架 + 自然口语展开 + 工程取舍 + 追问预判（120–260 字）。",
}

_DEPTH_SPECS: dict[str, dict[str, str]] = {
    "basic": {
        "schema_knowledge": "- **关键词1**：用大白话说明它是什么（≤40字）\\n- **关键词2**：关键区别或触发条件（≤40字）\\n- （如有并列概念，可附一张 2–4 行紧凑对比表）",
        "schema_example": "✅ 适合：一句具体正例\\n❌ 误用：一句常见误用（或 1 条最小命令 + 人话注释）",
        "schema_question": "短平快的精准提问、关键词回忆或概念辨析（避免写成冗长开放题）",
        "schema_answer": "**一句话定义**：…\\n**关键区分**：…\\n**易混点**：…（精炼 40–110 字）",
        "rules": """- **模式定位**：给初次扫盲或考前高频闪刷的「速记卡」，通俗度要求**最高**——刚接触这个概念的人也要 15 秒看懂。
- **knowledge（核心要点 & 易混辨析）**：3–5 条超短速记锚点，每条尽量 ≤ 40 字，用 `**加粗**` 标出关键词；若原文涉及 2 个及以上并列概念，优先补 1 张 2–4 行的紧凑 Markdown 对比表。
- **example（正误速查）**：保持极短（1–3 行），用 `✅ 适合：…` / `❌ 误用：…` 形成强烈对照，或给 1 条最小命令配 1 句人话说明。不要写长篇故事。
- **mnemonic（记忆口诀）**：**高优先级**，30 字以内一句，优先用压缩对比句、数字锚点或生活类比（如“volume 传家、bind 借用、tmpfs 草稿”）。
- **question**：问法短平快、一眼能答（聚焦“是什么/放哪/谁负责/A 和 B 差哪/哪个会丢”），不要写“请结合项目详细谈谈”。
- **answer（精炼 40–110 字，禁止写成长文）**：必须使用以下加粗分层标记开头（至少保留 `**一句话定义**：` 与另外 1 层；原文撑不起的层可省略）：
  - `**一句话定义**：` 先用大白话点透本质，再括注标准术语（1 句）。
  - `**关键区分**：` 与最容易混淆概念的一刀切区别，或核心适用条件（1–2 句）。
  - `**易混点**：` 1 个最容易记反/踩中的坑（1 句）。""",
        "good_example": """好例子（基础记忆 · 速记卡，同题示范）：
{
  "title": "Docker tmpfs 挂载与三类存储区分",
  "mnemonic": "volume 传家、bind 借用、tmpfs 草稿",
  "knowledge": "- **tmpfs（内存临时盘）**：把文件直接存在内存里，不落磁盘，容器一停数据就清空。\\n- **适用场景**：只放临时缓存或敏感临时数据（不想留在硬盘上）。\\n- **两种写法**：`--tmpfs` 适合快捷挂载；`--mount` 可显式设大小上限（`tmpfs-size`）。\\n\\n| 挂载方式 | 存在哪 | 容器停止后 |\\n| --- | --- | --- |\\n| `volume` | Docker 管理的磁盘 | 保留 |\\n| `bind mount` | 宿主机指定目录 | 保留 |\\n| `tmpfs` | 宿主机内存 | 清空 |",
  "example": "✅ 适合：接口临时缓存、不想落盘的敏感临时文件（`--mount type=tmpfs,target=/app/cache,tmpfs-size=100m`）。\\n❌ 误用：存放数据库文件或需要重启保留的业务数据。",
  "question": "Docker 的 volume、bind mount、tmpfs 各自把数据存在哪？哪一种容器停止即丢失？",
  "answer": "**一句话定义**：`tmpfs` 就是挂在内存里的临时“草稿纸”文件系统，读写不落盘。\\n**关键区分**：`volume` 归 Docker 管且存磁盘，`bind mount` 直接映射宿主机目录，只有 `tmpfs` 存在内存里、容器停止即清空。\\n**易混点**：别误把 `tmpfs` 当普通磁盘用，重启后数据全丢。",
  "tags": ["Docker", "存储", "tmpfs"],
  "source_index": 1,
  "source_refs": [{"filename": "docker.md", "header_path": "Docker > tmpfs"}]
}""",
    },
    "understand": {
        "schema_knowledge": "- **直觉/原因**：先说为什么需要它（附生活类比）\\n- **步骤/因果**：当 A 发生 → 触发 B → 得到 C\\n- **边界条件**：缺少前提 D 时会怎样",
        "schema_example": "具体场景与量化推演（必须带数字/代码/配置对比，并展示改变条件后的 Before/After 或反例）",
        "schema_question": "场景推演、排障或量化对比题（问“如果这样做会发生什么 / 为什么比另一种快 / 不设限制会怎样”）",
        "schema_answer": "**结论**：…\\n**推演过程**：…\\n**反例与边界**：…（重因果 100–220 字）",
        "rules": """- **模式定位**：费曼式「推演卡」，目标是让用户彻底明白“**为什么**这样设计、一步步怎么发生、不这样会出什么事”，不是背定义。
- **通俗化要求**：遵循「**生活直觉/比方 → 人话因果链 → 对应回原文术语/代码/数字**」，把抽象机制翻译成大脑里能演一遍的画面。
- **knowledge（原理链条）**：3–4 条因果/步骤链，用 `→` 或 `因为…所以…` 串起来；首次出现的术语（如 `overlayfs`、`内存页`）紧跟括号大白话解释。
- **example（场景与推演 · 本卡 C 位）**：**必须写扎实**，让读者算清一笔账或看懂前后对比：
  - 概念涉及量化（大小、复杂度、头数、超时、比例）时，必须给出具体数字或算一笔对比账；
  - 涉及命令/代码/配置时，用 fenced code block 展示，并写出“改了一个条件之后（Before/After 或反例）”会发生什么；
  - 可用 1 行简洁 ASCII 箭头画出路径（例：`写入 → 跳过磁盘写层 → 直接进内存`）。
  - 严禁只写“某某框架用了它”的空洞事实陈述。
- **question**：围绕“为什么 / 换个条件会怎样 / 线上出什么现象”出场景推演题，不要只问“XX 的定义是什么”。
- **answer（重因果 100–220 字）**：必须使用以下加粗分层标记开头（至少保留 `**结论**：` 与另外 1 层；原文撑不起可省；不得照抄 `knowledge` 换顺序复述）：
  - `**结论**：` 1–2 句直答 question 的现象或原因。
  - `**推演过程**：`（或 `**推导**：` / `**机制**：`）按一步步因果说清“为什么成立”，可用 1 句生活类比（标明“就像/好比”）帮读者建立直觉，并把关键代码/参数嵌进去。
  - `**反例与边界**：`（或 `**边界**：` / `**易错点**：`）改变哪个前提就会失效或爆雷（例如不设上限、数据需持久化）。""",
        "good_example": """好例子（例子理解 · 推演卡，同题示范）：
{
  "title": "为什么 tmpfs 读写快，又不适合存持久化数据？",
  "mnemonic": "绕开磁盘草稿纸，快是快，停电（停容器）就清桌",
  "knowledge": "- **直觉痛点**：普通容器写文件要走 `overlayfs`（容器自带的分层磁盘文件系统），每次落盘有额外开销，还会把临时垃圾留进容器写层。\\n- **核心因果**：挂载 `tmpfs`（内存临时盘）后，`应用写入 → 绕过 overlayfs → 直接进内存页` → 速度更快且不脏磁盘层。\\n- **硬边界**：内存不是持久存储，一旦容器停止，这块内存被回收，里面文件瞬间消失；且若不设大小上限，会持续吃掉宿主机内存。",
  "example": "对比**不设上限 vs 设 100MB 上限**的两笔账：\\n```bash\\n# 不设上限（风险写法）\\ndocker run --tmpfs /app/cache myapp\\n# 显式限制 100MB（安全写法）\\ndocker run --mount type=tmpfs,target=/app/cache,tmpfs-size=100m myapp\\n```\\n- **Before（不设上限）**：如果业务误往 `/app/cache` 写了 1 个 `2GB` 的临时文件，会直接吃掉宿主机 `2GB` 内存。\\n- **After（设 `tmpfs-size=100m`）**：写满 `100MB` 立刻报错 `No space left`，把风险关在笼子里。",
  "question": "往没设上限的 tmpfs 里写一个 2GB 临时文件会发生什么？为什么它比写进容器默认目录快？",
  "answer": "**结论**：它会直接占掉宿主机 2GB 内存；它比默认目录快是因为读写根本不经过磁盘写层。\\n**推演过程**：就像在桌面草稿纸上记数，不用每次都去翻厚笔记本归档——`tmpfs` 绕过了 `overlayfs`（容器的分层磁盘写层），数据直接落在内存页里，因此省掉了落盘开销、也不会把临时文件写进容器镜像层。但正因为完全住在内存里，没有 `tmpfs-size` 闸门时就会不断吞噬宿主机 RAM。\\n**反例与边界**：如果用来存重启后仍需要的配置或数据库，容器一停就会彻底丢失，必须改用落盘的 `volume`；只要用 `tmpfs`，都建议显式配 `--mount ...,tmpfs-size=100m`。",
  "tags": ["Docker", "tmpfs", "原理推演"],
  "source_index": 1,
  "source_refs": [{"filename": "docker.md", "header_path": "Docker > tmpfs"}]
}""",
    },
    "interview_expression": {
        "schema_knowledge": "- 1. 先定调：一句选型/结论提词（≤18字）\\n- 2. 讲机制：核心原因与对比提词（≤18字）\\n- 3. 补取舍：限制参数与踩坑提词（≤18字）",
        "schema_example": "可直接套用的 1–2 句工程取舍/过渡话术（引用原文真实参数或命令，不编造项目数字）",
        "schema_question": "面试官真实口吻的开放提问（如“实际场景下你会怎么选型？最容易踩什么坑？”）",
        "schema_answer": "**开场定调**：…\\n**展开阐述**：…\\n**取舍与踩坑**：…\\n**追问预判**：…（可口述 120–260 字）",
        "rules": """- **模式定位**：模拟面试现场的「口述卡」，目标是帮用户组织出 **45–90 秒能自然脱口而出**的回答，既专业又像真人在聊天，不像在背教科书。
- **通俗化与专业平衡**：保留面试官期待的标准术语，但**每个关键术语都要紧跟半句“它干了什么/解决什么问题”的动作解释**；多用自然口语过渡（如“简单来说 / 核心原因是 / 具体落地上 / 线上最需要注意的一点是”），避免生硬的 `1) 2) 3)` 书面条列腔。
- **knowledge（3 步提词骨架）**：**只写 3 条**极短提纲节点（每条尽量 ≤ 18 字），像演讲提词器一样，方便用户自测时瞄一眼自己组织整段话——不要在这里提前把整段回答写完！
- **example（工程取舍句）**：给 1–2 句可直接嵌进面试回答的**对比/落地过渡句**（用引号包起来，引用原文里的真实命令、参数或对比维度；**严禁编造候选人的项目指标或虚构经历**）。
- **question**：写成面试官在真实面试里会脱口而出的开放提问（聚焦选型、设计取舍、排障思路或高频追问）。
- **answer（自然口述 120–260 字）**：必须使用以下加粗分层标记开头（至少保留 `**开场定调**：` 与另外 1 层；原文撑不起的层可省）：
  - `**开场定调**：` 1 句直接亮出结论或选型答案，先稳住面试官。
  - `**展开阐述**：` 用连贯的口语讲清核心机制、关键对比或具体用法（把专业术语落地成动作）。
  - `**取舍与踩坑**：` 主动补充什么场景不适用、上线最容易踩什么坑以及怎么规避。
  - `**追问预判**：`（可选，原文有料再写，严禁编造）用 1 句写出“面试官可能接着问：…… → 一句话回应：……”。""",
        "good_example": """好例子（面试表达 · 口述卡，同题示范）：
{
  "title": "面试如何答清 Docker tmpfs 的选型与避坑",
  "mnemonic": "先说临时不落盘，再讲绕开写层快，最后补上限防爆内存",
  "knowledge": "- 1. 先定调：临时/敏感用 tmpfs，持久用 volume\\n- 2. 讲原理：绕开 overlayfs 写层，直落内存页\\n- 3. 补避坑：显式设 tmpfs-size，防吃光内存",
  "example": "可直接套用的过渡句：“如果只是缓存或不想落盘的敏感临时文件，我会优先选 `tmpfs`，而且线上习惯用 `--mount type=tmpfs,target=/app/cache,tmpfs-size=100m` 这种显式写法，顺手把内存上限锁死。”",
  "question": "容器里如果既要存临时缓存，又要考虑敏感数据不落盘，你会怎么选挂载方式？用的时候最需要注意什么？",
  "answer": "**开场定调**：这种场景我会选 `tmpfs`，它把数据直接放在内存里、容器一停就清空，刚好兼顾速度和不落盘。\\n**展开阐述**：简单来说，Docker 常见的三种挂载各司其职——需要持久化的用 `volume`（由 Docker 管理落盘），开发期想直接改宿主机文件的用 `bind mount`，而 `tmpfs` 专门处理临时数据。它之所以快，是因为读写绕过了 `overlayfs`（容器自带的分层磁盘写层），直接落在内存页上，也不会把垃圾文件写进容器层。\\n**取舍与踩坑**：不过有两点我一定会特别注意：一是绝对不能把重启后还要保留的数据放进去，否则容器一停就丢；二是上线不能只用裸的 `--tmpfs`，建议改用 `--mount` 显式加上 `tmpfs-size` 上限，避免某个大临时文件把宿主机内存吃光。\\n**追问预判**：面试官可能接着问：`--tmpfs` 和 `--mount` 有什么区别？ → 一句话回应：前者是快捷简写，后者更显式、能声明 `tmpfs-size` 等关键参数，生产上更可控。",
  "tags": ["Docker", "tmpfs", "面试表达"],
  "source_index": 1,
  "source_refs": [{"filename": "docker.md", "header_path": "Docker > tmpfs"}]
}""",
    },
}


def build_knowledge_training_prompt(topic_name: str, depth: str, sections_json: str, target_count: int) -> str:
    effective_depth = depth if depth in _DEPTH_SPECS else "understand"
    depth_hint = DEPTH_HINTS[effective_depth]
    spec = _DEPTH_SPECS[effective_depth]
    return f"""请基于下面的知识库片段，为「{topic_name}」生成最多 {target_count} 张高质量记忆训练卡片。
当前训练深度：{depth_hint}

输出 JSON 数组，每个元素结构如下：
{{
  "title": "知识点标题，聚焦一个可讲清楚的概念",
  "mnemonic": "一句 30 字以内的记忆钩子（可选，优先压缩对比句/数字锚点/生活类比）",
  "knowledge": "{spec['schema_knowledge']}",
  "example": "{spec['schema_example']}",
  "question": "{spec['schema_question']}",
  "answer": "{spec['schema_answer']}",
  "tags": ["标签1", "标签2"],
  "source_index": 1,
  "source_refs": [
    {{"filename": "来源文件名", "header_path": "标题路径"}}
  ]
}}

本深度专属写作要求（必须严格遵守，不要写成其他深度）：
{spec['rules']}

通用硬约束：
1. 不要追求覆盖所有片段，优先选择信息密度高、能讲清楚的片段；每张卡只讲一个中心知识点。
2. 通俗优先：先讲人话再挂术语，首次出现的冷门术语/缩写紧跟 4–12 字大白话解释，禁止一句堆砌 3 个以上未解释术语。
3. 事实性断言（结论、机制、数字、命令、参数、边界）严格来自下方片段，信息不足就跳过，**绝不编造**；`mnemonic` 与生活类比属于记忆手段，不得借此引入原文外的新技术事实。
4. `answer` 的加粗分层标记是硬格式，缺少对应分层标记会被系统当作低质量卡片直接丢弃。
5. `source_index` 必须是输入片段里的 `index`；`source_refs` 必须与 `source_index` 对应。
6. 不生成考试分数、评分维度、难度等级；禁止出现“片段里提到 / 原文说”等字眼。

{spec['good_example']}

坏例子（不要这样写）：
- 把学习计划/目录做成卡："Day 1-3：数组 + 字符串，25 题"
- 术语堆砌不解释："通过写时复制的联合挂载绕过内核页缓存实现瞬态隔离"（没有一句人话）
- 三个模式写成一个样：选了基础记忆却写 220 字面试稿，或选了面试表达却在 `knowledge` 里抄满整段答案
- `answer` 缺少分层标记，或只写一句干巴巴的“tmpfs 是内存文件系统。”
- `mnemonic` 写成“XX 很重要，要好好理解”（没有覆盖任何区分点）

知识库片段：
{sections_json}
"""


KNOWLEDGE_CARD_FOLLOWUP_SYSTEM = get_role("knowledge_card_tutor").identity + """

必须遵守：
- **简要、好懂、服务于记忆**：默认控制在 **60–180 字**（用 1–2 个短段或 2–3 条短要点），绝不展开长篇大论。
- **先讲人话、再挂术语**：如果用户在问某个术语或“没看懂”，先用一句大白话或生活类比（标明“就像/好比”）讲透它在干嘛，再对应回标准术语。
- **事实边界诚实**：优先依据当前卡片内容与附带的原始知识库片段作答，不编造候选人的项目经历或数据。如果用户的追问超出了卡片与原文范围，可以在简短准确解答前明确加上 `（补充说明，不在原卡片内）`，不假装来自原文。
- **帮用户焊进记忆**：只要自然贴切，结尾顺手附 1 句 `**一句话记法**：…`（≤ 25 字），否则不要硬凑。
- 可使用轻量 Markdown（加粗、行内代码、简短列表）；禁止输出客套开场白（如“好问题！”“非常乐意为你解答”）。
"""


def build_card_followup_prompt(
    *,
    title: str,
    depth: str,
    question: str,
    knowledge: str,
    example: str,
    answer: str,
    mnemonic: str = "",
    source_excerpt: str = "",
    history: list[dict[str, str]] | None = None,
    user_question: str,
) -> list[dict[str, str]]:
    depth_label = {
        "basic": "基础记忆（速记卡）",
        "understand": "例子理解（推演卡）",
        "interview_expression": "面试表达（口述卡）",
    }.get(depth, "例子理解（推演卡）")
    card_lines = [
        f"当前卡片标题：{title}",
        f"当前卡片深度：{depth_label}",
        f"自测问题：{question}",
    ]
    if mnemonic:
        card_lines.append(f"记忆口诀：{mnemonic}")
    card_lines.extend([
        f"核心内容：\n{knowledge}",
        f"示例/对照：\n{example}",
        f"参考答案：\n{answer}",
    ])
    if source_excerpt:
        card_lines.append(f"关联知识库原文摘录（供核对事实）：\n{source_excerpt}")
    context_block = "\n\n".join(card_lines)

    messages: list[dict[str, str]] = [
        {"role": "system", "content": f"{KNOWLEDGE_CARD_FOLLOWUP_SYSTEM}\n\n---\n{context_block}"},
    ]
    for item in (history or [])[-4:]:
        q = str(item.get("question") or "").strip()
        a = str(item.get("answer") or "").strip()
        if q and a:
            messages.append({"role": "user", "content": q})
            messages.append({"role": "assistant", "content": a})
    messages.append({"role": "user", "content": user_question.strip()})
    return messages
