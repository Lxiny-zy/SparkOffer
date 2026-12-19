# 知识卡片：散落 / 聚合两种模式

知识卡片有两种用法：

- **散落**：用户自选一个知识库（topic），系统从该库抽样原文生成卡片。
- **聚合**：以简历为中心，跨账户下全部知识库建立一份「简历 → 追问知识点 → 知识库章节」的索引，再按简历生成更有针对性的卡片。

| 模式 | 入口 | 卡片来源 |
|---|---|---|
| 散落 | `POST /api/knowledge-training/cards` | 用户所选 topic 的原文抽样 |
| 聚合 | `POST /api/knowledge-training/resume-index/build` → `POST /api/knowledge-training/resume-cards` | 简历索引里已绑定的全部知识库章节 |

两种模式共用：卡片 prompt 与质量校验（`knowledge_training.normalize_training_cards`）、`knowledge_cards` 落库与去重、SM-2 复习、熟悉度自评。

两种模式都坚持同一条原则：**卡片事实只来自知识库原文**，不用模型自身知识直接出卡。

---

## 1. 索引构建流水线

```
简历 PDF（复用 POST /api/resume/upload，每用户一份）
  └─ pypdf 抽全文（不是 top-k chunk；扫描件/加密件给出明确提示）
     └─ LLM 深度分析 → anchors[项目/经历/技能/教育] → points[追问知识点, priority, why, keywords]
        └─ 词法召回：对账户下全部 topic 的可训练章节打分，每个知识点取前 6 个候选
           └─ LLM 校验：只能从该知识点自己的候选里选，最多 4 个
              └─ 组装索引 + 覆盖统计 → resume_card_indexes.payload
```

- **稳定 ID**：锚点、知识点 ID 是标题/名称的哈希。简历小改后重建，同名知识点 ID 不变，已出卡的覆盖统计会延续。
- **缺口不补**：没有任何知识库章节对应的知识点标为「知识库缺口」，不用模型知识补卡（可以显式触发 AI 补写，见第 2 节）。
- **召回用词法而非向量**：确定性强、零 embedding 成本，在 numpy 和 Qdrant 两种部署下行为一致。语义判断交给校验那一次 LLM 调用。
- **校验失败的降级**：校验调用失败，或回复漏掉了某些知识点时，这些知识点改用更高门槛的词法绑定（得分 ≥ 4、最多 3 个），标注 `binding_method = lexical` 并写入 `warnings`，不冒充已校验。
- **调用次数有上限**：一次构建固定 2 次 LLM 调用（分析 + 校验），没有修复循环。

相关常量（`backend/resume_card_index.py` 与 `backend/prompts/resume_card_index.py`）：

| 常量 | 值 | 含义 |
|---|---|---|
| `MAX_RESUME_CHARS` / `MAX_RESUME_PAGES` | 40,000 / 40 | 简历全文字符 / 页数上限 |
| `MAX_ANCHORS` / `MAX_POINTS_PER_ANCHOR` | 12 / 8 | 锚点上限 / 每锚点知识点上限 |
| `MAX_POINTS` | 60 | 知识点总上限 |
| `CANDIDATES_PER_POINT` | 6 | 每个知识点的词法候选数 |
| `MAX_BINDINGS_PER_POINT` | 4 | 校验后每个知识点最多绑定的章节数 |
| `LEXICAL_FALLBACK_MIN_SCORE` / `LEXICAL_FALLBACK_MAX_BINDINGS` | 4.0 / 3 | 校验失败时词法降级的门槛与上限 |

---

## 2. 缺口补写（AI 补写进知识库）

缺口知识点也要能出卡，但不能让模型在卡片里凭空写事实。做法是先把 AI 写的内容落进知识库，再从知识库出卡：

```
POST /api/knowledge-training/resume-index/supplement  {point_ids?: [...]}   # 省略 = 全部缺口，单次最多 12 个
  └─ 一次 LLM 调用：每个缺口写一篇 <note id="p-…"> 笔记（多个二级标题，通用技术知识，不写候选人经历）
     └─ 质量门槛：未知 id、正文过短（去空白后少于 MIN_NOTE_CHARS）、少于 2 个二级标题 → 丢弃，该点仍是缺口并列入 failed
        └─ 写入知识库 topic「简历补充知识」(key=resume_gaps)，文件名 = 知识点 id（内容哈希，不用模型给的文本）
           └─ 直接绑定到自己那篇笔记的小节（映射已知，无需召回/校验），binding_method = ai_supplement
              └─ 触发该 topic 的向量索引重建；刷新知识库签名，自己写的文件不算「知识库变化」
```

- 笔记是普通知识库文件：用户可以在知识库页面查看、修改、删除；散落模式和面试 RAG 也能用到。对启用共享种子的账号，笔记写入用户覆盖层。
- 文件头标注「AI 补写 · 内容由 AI 生成，尚未经你核对」；对应卡片带 `resume_link.ai_supplement = true`，前端显示「AI 补写知识 · 建议核对」。
- 之后重建索引时，「简历补充知识」作为普通 topic 参与召回，笔记以正常方式重新绑定。
- 补写复用构建任务的后台机制：每个用户同一时间只跑一个任务，SSE 事件格式相同，断开连接后任务继续。

相关常量：`SUPPLEMENT_TOPIC_KEY = "resume_gaps"`、`MAX_SUPPLEMENT_POINTS = 12`、`MIN_NOTE_CHARS`。

---

## 3. 运行时语义

- **脱离请求的进程内任务**：构建由 `resume_index_jobs.py` 管理（`MAX_CONCURRENT_BUILDS = 2`，每用户 1 个）。浏览器断开只停止观察；再次调用 build 接口会接回正在运行的任务，并从头回放进度事件。
- **失败不覆盖成功结果**：`resume_card_indexes` 每用户一行，`payload` 是最近一次**成功**的索引，构建失败或中断不会清掉它；`build_status` 只反映最近一次尝试。
- **重启**：进程重启会丢失运行中的任务；遗留的 `building` 行在下次读取状态时收为「中断」，旧索引继续可用。
- **过期提示**：`GET /api/knowledge-training/resume-index` 比对当前简历的 SHA-256 和知识库文件指纹，在 `stale` 中给出（`resume_changed` / `knowledge_changed`），但**不会自动重建**——重建要花 LLM 调用，留给用户显式触发。
- **出卡选点**：先按「已出卡数少 → 优先级高 → 带种子的随机打乱」排序；同一知识点内优先取尚未出过卡的章节。可以限定到某个锚点或某个知识点。
- **卡片归属**：聚合卡片仍按来源章节归属到对应 topic（散落模式下该 topic 也能看到），另外带 `resume_point_id` / `resume_link`。如果同一张卡已在散落模式生成过，只补上简历关联，原有内容和复习记录都不覆盖。
- **过滤**：「到期复习」和「已保存」在聚合模式下用 `origin=resume` 过滤，范围跨 topic。

---

## 4. 文件

| 文件 | 内容 |
|---|---|
| `backend/resume_card_index.py` | 领域逻辑：PDF 抽取、分析规范化、召回、校验解析、组装、出卡选点、缺口补写 |
| `backend/resume_index_jobs.py` | 脱离请求的构建任务与事件回放 |
| `backend/storage/resume_card_index.py` | `resume_card_indexes` 读写 |
| `backend/prompts/resume_card_index.py` | 分析、校验、缺口补写、简历出卡 prompt |
| `backend/routers/knowledge_training.py` | `/resume-index`、`/resume-index/build`、`/resume-index/supplement`、`/resume-cards`，以及 `origin` 过滤 |
| `frontend/src/components/ResumeCardIndexPanel.tsx`、`frontend/src/pages/KnowledgeTraining.tsx` | 前端 |
| `tests/test_resume_card_index.py`、`frontend/tests/browser/knowledge-resume.spec.ts` | 测试 |

---

## 5. 已知限制

- 词法召回依赖 LLM 给出的关键词。知识库里用词差异很大的同义表述可能召回不到，表现为假缺口；补充关键词或调整知识库标题后重建即可。
- 单进程任务注册表，与现有训练任务的部署形态一致，不是分布式队列。
- 输入规模受上表常量限制（简历全文 40,000 字符、知识点 60 个、锚点 12 个）。
