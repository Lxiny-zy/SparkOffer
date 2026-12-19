# SparkOffer 技术文档

面向贡献者的技术文档。代码是唯一基准：文档与代码冲突时以代码为准，文中按「文件 + 符号名」引用代码。

## 总览

- [architecture.md](architecture.md)：后端模块地图、三条训练链路、RAG 检索管线、画像更新、掌握度与 SM-2、评测体系、关键常量表。

## 设计文档

| 文档 | 内容 |
|---|---|
| [design/llm-config.md](design/llm-config.md) | 模型渠道配置、主备调度、单源容量声明与完整请求检查，旧配置迁移 |
| [design/shared-seed-and-hybrid-retrieval.md](design/shared-seed-and-hybrid-retrieval.md) | 共享种子 Copy-on-Write 知识库、Embedding 吞吐与限流隔离、Dense + BM25 RRF 混合检索、简历面试阶段动态检索 |
| [design/knowledge-cards.md](design/knowledge-cards.md) | 知识卡片的散落 / 简历聚合两种模式、简历索引流水线、AI 缺口补写 |
| [design/assistant-skills-and-policy.md](design/assistant-skills-and-policy.md) | 浮动助手的工具策略层与交接围栏、渐进披露教练技能、上下文负载账本、回合预算、推理参数探测、JD 三层缺口与 Claim 止损 |
| [design/prompt-architecture.md](design/prompt-architecture.md) | 提示词静态积木与零占位符守卫、`L0 → L3` 四层消息结构、反回声设计、前缀缓存验证（测试 + token 账本） |

## 部署

- [../DEPLOYMENT.md](../DEPLOYMENT.md)：Docker Compose 部署、HTTPS 入口、Qdrant / Redis、资源封顶、备份与恢复、数据留存、健康检查。
