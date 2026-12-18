import { expect, test, type Page, type Route } from "@playwright/test";

const ownerUser = {
  id: "mobile-owner",
  name: "移动端测试",
  email: "mobile@example.invalid",
  is_owner: true,
};

const json = (route: Route, value: unknown) =>
  route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify(value),
  });

const savedCards = [
  {
    id: "m-card-1",
    topic: "agent",
    title: "LangGraph 检查点中断与恢复",
    question: "多 Agent 工作流遇到高风险工具调用需要人工审批时，如何挂起并无损恢复上下文？",
    answer:
      "**开场定调**：我会用 `SqliteSaver` 检查点配合 `interrupt(payload)` 做人工介入。\n" +
      "**展开阐述**：节点触发 `interrupt()` 时把图状态按 `thread_id` 落盘挂起；审批完成后带同一个 `thread_id` 发送 `Command(resume=结果)` 续跑。\n" +
      "**取舍与踩坑**：恢复必须复用原 `thread_id`，且中断点之前的副作用需要幂等保护。\n" +
      "**追问预判**：面试官可能追问：它和普通异常重试有什么区别？ → 普通重试从头跑，它从检查点精确续跑。",
    knowledge: "- 1. 先定调：检查点 + interrupt 挂起\n- 2. 讲机制：同 thread_id + Command(resume) 续跑\n- 3. 补避坑：前置副作用必须幂等",
    example: "“线上我会把高危操作封进 `interrupt(payload)`，外部审批后用同一 `thread_id` 恢复。”",
    mnemonic: "检查点存档，interrupt 冻结，Command 续跑",
    tags: ["LangGraph", "HITL", "Agent"],
    depth: "interview_expression",
    familiarity: "uncertain",
    review_count: 1,
    next_review: "2020-01-01T00:00:00Z",
    sr_state: { interval_days: 1, ease_factor: 2.5, repetitions: 1, next_review: "2020-01-01T00:00:00Z" },
    follow_ups: [],
    source_refs: [{ filename: "langgraph_hitl.md", header_path: "检查点 > 人工介入" }],
    resume_link: {
      anchor_id: "a-agent",
      anchor_title: "多 Agent 发布编排平台",
      point_id: "p-hitl",
      point_name: "LangGraph HITL 中断恢复",
      priority: "high",
    },
  },
  {
    id: "m-card-2",
    topic: "rag",
    title: "RRF 倒数排名融合",
    question: "为什么混合检索常用 RRF 而不是直接把向量分和 BM25 分相加？",
    answer: "**一句话定义**：RRF 只按各路排名倒数求和，天然规避不同检索器的量纲差异。\n**关键区分**：`score = Σ 1/(k + rank_i)`，`k=60` 平滑头部名次。\n**易混点**：RRF 丢弃原始置信度，下游仍需 Reranker 精排。",
    knowledge: "- **RRF**：只看名次不看原始分数\n- **线性加权**：需先做分数归一化",
    example: "✅ 适合：Dense + BM25 跨量纲融合\n❌ 误用：单路检索内部重排",
    mnemonic: "异构检索看名次，倒数平滑六十起",
    tags: ["RAG", "Hybrid"],
    depth: "basic",
    familiarity: "known",
    review_count: 2,
    next_review: "2099-01-01T00:00:00Z",
    sr_state: { interval_days: 6, ease_factor: 2.6, repetitions: 2, next_review: "2099-01-01T00:00:00Z" },
    follow_ups: [],
    source_refs: [{ filename: "hybrid_rrf.md", header_path: "混合检索 > RRF" }],
  },
];

async function setupAuthenticatedMobileMocks(page: Page) {
  await page.addInitScript((u) => {
    localStorage.setItem("token", "mobile-test-token");
    localStorage.setItem("user", JSON.stringify(u));
    // Simulate a stale mid-screen desktop drag position to ensure mobile never renders a mid-screen floating mascot
    localStorage.setItem(
      "sparkoffer.assistant.position",
      JSON.stringify({ x: 0, y: 380, peeking: true }),
    );
  }, ownerUser);

  await page.context().route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.hostname !== "127.0.0.1") return route.abort();
    const path = url.pathname;
    if (path === "/version") return json(route, { git_sha: "mobile-contract" });
    if (!path.startsWith("/api/")) return route.continue();

    if (path === "/api/auth/me") return json(route, ownerUser);
    if (path === "/api/topics") {
      return json(route, {
        agent: { name: "Agent 工程", icon: "Brain", enabled: true },
        python: { name: "Python 核心", icon: "Terminal", enabled: true },
      });
    }
    if (path === "/api/workspace") {
      return json(route, {
        topics: { agent: { name: "Agent 工程", icon: "Brain" } },
        profile: {
          topic_mastery: { agent: { score: 78, last_assessed: "2026-12-10" } },
          stats: { total_sessions: 4, score_history: [{ date: "2026-12-10", avg_score: 7.8 }] },
          weak_points: [],
        },
        target: null,
        targets: [],
        recent_sessions: [],
        plan: {
          id: "m-plan",
          minutes: 30,
          tasks: [
            {
              id: "t1",
              title: "Agent 工程 · 专项巩固",
              reason: "巩固 LangGraph 检查点机制",
              status: "planned",
              session_id: null,
              estimated_minutes: 15,
              kind: "topic_drill",
              topic: "agent",
            },
          ],
        },
      });
    }
    if (path === "/api/training-runs") return json(route, { items: [] });
    if (path === "/api/knowledge/rebuild-status") return json(route, { active: false, tasks: [] });
    if (path === "/api/knowledge/overview") {
      return json(route, {
        topics: {
          python: {
            topic: "python",
            name: "Python 核心",
            icon: "Terminal",
            enabled: true,
            file_count: 2,
            total_chars: 2800,
            chunk_count: 12,
            evolution_count: 1,
            last_any_update_at: Date.now() - 60_000,
          },
        },
        summary: {
          total_topics: 1,
          enabled_topics: 1,
          total_files: 2,
          total_chars: 2800,
          total_chunks: 12,
          total_evolutions: 1,
        },
      });
    }
    if (path === "/api/knowledge/chunk-counts") return json(route, { counts: { python: 12 }, total: 12 });
    if (path === "/api/knowledge/python/core") {
      return json(route, {
        files: [
          { filename: "README.md", content: "# Python 异步并发\n\n`asyncio` 事件循环与取消传播。", content_loaded: true, version: "v1" },
          { filename: "gil.md", content: "# GIL 机制", content_loaded: true, version: "v1" },
        ],
      });
    }
    if (path === "/api/knowledge/python/high_freq") return json(route, { content: "## 高频考点", version: "v1" });
    if (path === "/api/knowledge/python/stats") {
      return json(route, { file_count: 2, total_chars: 2800, chunk_count: 12, evolution_count: 1 });
    }
    if (path === "/api/knowledge/python/hidden-builtins") return json(route, { items: [] });
    if (path === "/api/knowledge-training/availability") {
      return json(route, {
        topics: {
          agent: {
            name: "Agent 工程",
            icon: "Brain",
            enabled: true,
            file_count: 3,
            chunk_count: 16,
            available: true,
            due_count: 1,
            saved_count: 2,
          },
        },
      });
    }
    if (path === "/api/knowledge-training/resume-index") {
      return json(route, {
        resume: { filename: "示例候选人_简历_Agent开发_20261215.pdf" },
        build: { status: "succeeded", error: "", started_at: null },
        built_at: "2026-12-18T06:00:00Z",
        stale: { resume_changed: false, knowledge_changed: false },
        index: {
          version: 1,
          resume: { filename: "示例候选人_简历_Agent开发_20261215.pdf", sha256: "sha", chars: 2400 },
          candidate_summary: "AI Agent 工程师",
          target_roles: ["Agent 开发工程师"],
          binding_method: "verified",
          warnings: [],
          stats: {
            anchors: 1,
            points: 60,
            bound_points: 43,
            gap_points: 17,
            bound_sections: 5,
            topics: { agent: { name: "Agent 工程", points: 43 } },
          },
          card_totals: { cards: 2, known: 1, due: 1 },
          anchors: [
            {
              id: "a-agent",
              title: "多 Agent 发布编排平台",
              kind: "project",
              evidence: "基于 LangGraph 构建带人工审批门控的发布流水线",
              points: [
                {
                  id: "p-hitl",
                  name: "LangGraph HITL 中断恢复",
                  priority: "high",
                  why: "核心架构亮点",
                  keywords: ["interrupt", "Command"],
                  bindings: [{ topic: "agent", topic_name: "Agent 工程", filename: "langgraph.md", header_path: "HITL", score: 9 }],
                  binding_method: "verified",
                  card_stats: { cards: 1, known: 0, due: 1 },
                },
              ],
            },
          ],
        },
      });
    }
    if (path.startsWith("/api/knowledge-training/cards/saved")) {
      return json(route, { items: savedCards, total: savedCards.length });
    }
    if (path === "/api/qa-arena/sessions") {
      return json(route, {
        sessions: [{ id: "qa-m1", title: "Redis 分布式锁追问", created_at: "2026-12-18T01:00:00Z", updated_at: "2026-12-18T01:00:00Z" }],
        total: 1,
      });
    }
    if (path === "/api/qa-arena/sessions/qa-m1/messages") {
      return json(route, {
        messages: [
          { role: "user", content: "Redlock 为什么在时钟跳跃下会有争议？", created_at: "2026-12-18T01:00:00Z" },
          { role: "assistant", content: "核心在于 **fencing token（栅栏令牌）** 缺失时无法靠墙上时钟保证互斥。", created_at: "2026-12-18T01:00:05Z" },
        ],
      });
    }
    if (path === "/api/interview/session/resume-1") {
      return json(route, {
        session_id: "resume-1",
        mode: "resume",
        topic: "agent",
        phase: "technical",
        progress: "3/5 技术考察",
        transcript: [
          { role: "assistant", content: "聊聊你在 LangGraph 中如何保证中断恢复前后的数据一致性？" },
        ],
        resume_state: { phase: "technical", is_finished: false, recoverable: true },
        meta: {},
      });
    }
    if (path === "/api/interview/session/drill-1") {
      return json(route, {
        session_id: "drill-1",
        mode: "topic_drill",
        topic: "agent",
        questions: [
          { id: 1, question: "解释幂等键与状态机在异步重试中的配合方式？", difficulty: 3, category: "可靠性" },
          { id: 2, question: "为什么前缀缓存要求 L0 系统提示词零动态占位符？", difficulty: 4, category: "LLM 工程" },
        ],
        transcript: [],
        meta: {},
      });
    }
    if (path === "/api/interview/review/rev-1") {
      return json(route, {
        mode: "topic_drill",
        topic: "agent",
        review: "整体回答结构清晰，能结合工程边界说明。",
        scores: [{ question_id: 1, score: 8.5, assessment: "机制准确，补充了幂等边界。" }],
        questions: [{ id: 1, question: "解释幂等键与状态机在异步重试中的配合方式？", difficulty: 3, focus_area: "异步幂等与重试一致性" }],
        answers: [{ question_id: 1, answer: "入队前由生产者生成唯一幂等键，消费端结合状态机流转去重。" }],
        overall: { avg_score: 8.5, summary: "掌握扎实" },
        meta: {},
      });
    }
    if (path === "/api/interview/rag-metrics/rev-1") return json(route, []);
    if (path === "/api/interview/session/rev-1/learning") {
      return json(route, { note: "", acknowledged: false, training_active_seconds: 120 });
    }
    if (path === "/api/profile") {
      return json(route, {
        name: "移动端测试",
        summary: "三年 AI Agent 与后端经验",
        stats: {
          total_sessions: 5,
          resume_sessions: 2,
          drill_sessions: 2,
          jd_sessions: 1,
          score_history: [
            { date: "2026-12-15", avg_score: 7.4, dimension_scores: { technical_depth: 7.5, communication: 7.8 } },
            { date: "2026-12-18", avg_score: 8.3, dimension_scores: { technical_depth: 8.4, communication: 8.2 } },
          ],
        },
        topic_mastery: {
          agent: { score: 84, sessions: 3, notes: "LangGraph 状态机与工具围栏扎实" },
          python: { score: 76, sessions: 2, notes: "异步取消传播需继续巩固" },
        },
        weak_points: [
          { id: "wp-1", topic: "python", point: "asyncio TaskGroup 取消传播边界", severity: "medium", count: 2 },
        ],
      });
    }
    if (path === "/api/profile/due-reviews") return json(route, []);
    if (path.startsWith("/api/graph")) {
      return json(route, {
        nodes: [
          { id: "n1", question: "LangGraph interrupt 与检查点恢复机制", score: 8.5, difficulty: 4, session_id: "rev-1", date: "2026-12-18" },
          { id: "n2", question: "前缀缓存 L0 零占位符约束", score: 7.5, difficulty: 3, session_id: "rev-1", date: "2026-12-18" },
        ],
        links: [{ source: "n1", target: "n2", similarity: 0.78 }],
      });
    }
    if (path.startsWith("/api/history") || path === "/api/interview/history") {
      return json(route, {
        items: [
          {
            session_id: "rev-1",
            mode: "topic_drill",
            topic: "agent",
            avg_score: 8.5,
            question_count: 5,
            has_review: true,
            created_at: "2026-12-18T04:00:00Z",
          },
        ],
        total: 1,
      });
    }
    if (path === "/api/favorites/tags") return json(route, ["可靠性"]);
    if (path.startsWith("/api/favorites")) {
      return json(route, {
        items: [
          {
            id: "fav-m1",
            question: "解释幂等键与状态机在异步重试中的配合方式？",
            user_answer: "生产者生成幂等键，消费者查状态机。",
            reference_answer: "结合唯一索引或 `SETNX` 兜底。",
            score: 8.5,
            assessment: "准确。",
            topic: "agent",
            tags: ["可靠性"],
            created_at: "2026-12-18T04:00:00Z",
          },
        ],
        total: 1,
      });
    }
    if (path.startsWith("/api/algorithm/cards")) {
      return json(route, {
        items: [
          {
            id: "algo-1",
            title: "LRU 缓存（哈希表 + 双向链表）",
            problem_text: "请你设计并实现一个满足 LRU (最近最少使用) 缓存约束的数据结构。",
            solution: "## 思路\n使用哈希表定位节点 + 双向链表维护访问顺序。",
            language: "python",
            difficulty: "medium",
            tags: ["哈希表", "链表"],
            note: "注意虚拟头尾节点简化边界",
            conversation_history: [],
            created_at: "2026-12-18T03:00:00Z",
          },
        ],
        total: 1,
      });
    }
    if (path.startsWith("/api/job-targets")) return json(route, { items: [] });
    if (path === "/api/resume/status") return json(route, { exists: true, has_resume: true, filename: "cv.pdf" });
    if (path.startsWith("/api/rag-eval/") || path.startsWith("/api/rag/")) return json(route, { items: [], history: [], status: { phase: "idle", done: 0, total: 0 } });
    if (path === "/api/diagnostics/summary") return json(route, {});
    if (path === "/api/diagnostics/errors" || path === "/api/diagnostics/rebuilds") return json(route, { items: [], stats: {} });
    if (path === "/api/settings/ai/channels") {
      return json(route, {
        llm: {
          channels: [
            {
              id: "ch-1",
              name: "Primary LLM",
              backend: "api",
              api_base: "https://api.example.invalid/v1",
              api_model: "deepseek-v3-very-long-model-identifier",
              keys: ["********#0"],
              enabled: true,
              priority: 1,
            },
          ],
          health: [],
        },
      });
    }
    if (path === "/api/settings/tuning") return json(route, { values: { retrieval: {} }, presets: {} });
    if (path.startsWith("/api/admin/")) return json(route, { items: [], total: 0 });
    if (path === "/api/assistant/welcome") return json(route, { message: "你好呀，我是小鱼学姐！" });
    if (path === "/api/assistant/history") return json(route, { messages: [] });
    if (path === "/api/assistant/turns") return json(route, { items: [] });
    return json(route, {});
  });
}

test("Mobile /knowledge-training collapses top chrome, scrolls cleanly, docks assistant in top bar, and opens deck drawer", async ({
  page,
}) => {
  const pageErrors: string[] = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));

  await setupAuthenticatedMobileMocks(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/knowledge-training?source=resume");

  // 1. Assistant button is docked cleanly in .sig-mobile-header (NOT floating mid-screen even with y=380 in localStorage!)
  const assistantBtn = page.locator('button[aria-label="Open assistant"]');
  await expect(assistantBtn).toHaveCount(1);
  const assistantBox = (await assistantBtn.boundingBox())!;
  expect(assistantBox.y).toBeLessThan(60);

  // 2. Switch to saved cards -> active card stage gets generous viewport height (> 70% of 844px) instead of a 220px peephole!
  await page.getByRole("button", { name: /已保存/ }).click();
  await expect(page.getByText("多 Agent 工作流遇到高风险工具调用需要人工审批时，如何挂起并无损恢复上下文？")).toBeVisible();

  const cardTop = await page
    .getByText("多 Agent 工作流遇到高风险工具调用需要人工审批时，如何挂起并无损恢复上下文？")
    .evaluate((el) => el.closest(".sig-card")?.getBoundingClientRect().top ?? 999);
  // Top chrome (mobile header ~50px + compact session bar ~40px + main top padding ~16px) is well under 160px (was ~480px!)
  expect(cardTop).toBeLessThan(160);

  // 3. Open mobile deck & filter bottom sheet via single-instance aside.sig-workspace-rail
  await page.getByRole("button", { name: /目录/ }).first().click();
  const rail = page.locator("aside.sig-workspace-rail");
  await expect(rail).toBeVisible();
  await rail.getByRole("button", { name: /RRF 倒数排名融合/ }).click();
  await expect(page.getByText("为什么混合检索常用 RRF 而不是直接把向量分和 BM25 分相加？")).toBeVisible();

  // 4. Open mobile assistant bottom sheet from top header without auto-popping keyboard focus onto textarea
  await assistantBtn.click();
  await expect(page.getByText("小鱼学姐")).toBeVisible();
  const activeTag = await page.evaluate(() => document.activeElement?.tagName);
  expect(activeTag).not.toBe("TEXTAREA");
  await page.getByRole("button", { name: "Close assistant" }).click();

  // 5. Zero horizontal overflow
  const hasOverflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
  expect(hasOverflow).toBe(false);
  expect(pageErrors).toEqual([]);
});

test("Public and /demo/* showroom routes render at compact 360x740 mobile viewport with zero horizontal overflow", async ({
  page,
}) => {
  const pageErrors: string[] = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));

  await page.setViewportSize({ width: 360, height: 740 });

  for (const pubRoute of ["/", "/login", "/demo", "/demo/knowledge", "/demo/assistant", "/demo/diagnostics"]) {
    await page.goto(pubRoute, { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(150);
    const overflow = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }));
    expect(overflow.scrollWidth, `Horizontal overflow on public route ${pubRoute}`).toBeLessThanOrEqual(
      overflow.innerWidth + 1,
    );
  }

  expect(pageErrors).toEqual([]);
});

test("Signed-in training and workspace routes render at compact 360x740 mobile viewport with zero horizontal overflow", async ({
  page,
}) => {
  test.setTimeout(60_000);
  const pageErrors: string[] = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));

  await page.setViewportSize({ width: 360, height: 740 });
  await setupAuthenticatedMobileMocks(page);

  const workspaceRoutes = [
    "/",
    "/workspace",
    "/training?mode=topic_drill",
    "/job-prep",
    "/knowledge",
    "/knowledge?topic=python",
    "/knowledge-training?source=scatter",
    "/qa-arena",
    "/interview/resume-1",
    "/interview/drill-1",
  ];

  for (const routePath of workspaceRoutes) {
    await page.goto(routePath, { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(150);
    const overflow = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }));
    expect(overflow.scrollWidth, `Horizontal overflow on signed-in route ${routePath}`).toBeLessThanOrEqual(
      overflow.innerWidth + 1,
    );
  }

  expect(pageErrors).toEqual([]);
});

test("Signed-in review, analytics, and ops routes render at compact 360x740 mobile viewport with zero horizontal overflow", async ({
  page,
}) => {
  test.setTimeout(60_000);
  const pageErrors: string[] = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));

  await page.setViewportSize({ width: 360, height: 740 });
  await setupAuthenticatedMobileMocks(page);

  const opsRoutes = [
    "/review/rev-1",
    "/algorithm",
    "/algorithm/collection",
    "/profile",
    "/graph",
    "/history",
    "/favorites",
    "/rag-dashboard",
    "/diagnostics",
    "/settings",
  ];

  for (const routePath of opsRoutes) {
    await page.goto(routePath, { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(150);
    const overflow = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }));
    expect(overflow.scrollWidth, `Horizontal overflow on signed-in route ${routePath}`).toBeLessThanOrEqual(
      overflow.innerWidth + 1,
    );
  }

  expect(pageErrors).toEqual([]);
});
