import { expect, test, type Page, type Route } from "@playwright/test";

const regularUser = {
  id: "doc32-user",
  name: "测试用户",
  email: "doc32@example.invalid",
  is_owner: false,
};

const ownerUser = {
  id: "doc32-owner",
  name: "管理员",
  email: "owner@example.invalid",
  is_owner: true,
};

const json = (route: Route, value: unknown) =>
  route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify(value),
  });

const sse = (route: Route, events: unknown[]) =>
  route.fulfill({
    status: 200,
    contentType: "text/event-stream",
    body: events.map((evt) => `data: ${JSON.stringify(evt)}\n\n`).join(""),
  });

async function setupMock(
  page: Page,
  user: typeof regularUser | typeof ownerUser,
  handler?: (route: Route, path: string, url: URL) => Promise<boolean>,
) {
  await page.addInitScript((u) => {
    localStorage.setItem("token", "doc32-token");
    localStorage.setItem("user", JSON.stringify(u));
  }, user);

  await page.context().route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.hostname !== "127.0.0.1") return route.abort();
    if (url.pathname === "/version") return json(route, { name: "SparkOffer", version: "1.0", git_sha: "doc32test", app_env: "test" });
    if (!url.pathname.startsWith("/api/")) return route.continue();
    if (await handler?.(route, url.pathname, url)) return;
    if (url.pathname === "/api/auth/me") return json(route, user);
    if (url.pathname === "/api/topics") {
      return json(route, {
        python: { name: "Python 核心", icon: "Code2", enabled: true },
        java: { name: "Java 并发", icon: "Cpu", enabled: true },
        agent: { name: "Agent 工程", icon: "Brain", enabled: true },
        system_design: { name: "系统设计", icon: "Layers", enabled: true },
      });
    }
    if (url.pathname === "/api/profile") {
      return json(route, { topic_mastery: {}, stats: { total_sessions: 0, score_history: [] }, weak_points: [] });
    }
    if (url.pathname === "/api/profile/due-reviews") return json(route, []);
    if (url.pathname === "/api/resume/status") return json(route, { has_resume: false });
    if (url.pathname === "/api/assistant/welcome") return json(route, { message: null });
    if (url.pathname === "/api/assistant/history") return json(route, { messages: [] });
    return json(route, {});
  });

  const errors: string[] = [];
  page.on("pageerror", (err) => errors.push(err.message));
  return errors;
}

test("FE4-04 & FE4-09: Training 页统一索引就绪状态、展示混合检索构成及降级/索引重建警告", async ({ page }) => {
  const errors = await setupMock(page, regularUser, async (route, path) => {
    if (path === "/api/knowledge/overview") {
      await json(route, {
        is_shared_seed: true,
        topics: {
          python: { topic: "python", name: "Python 核心", enabled: true, index_state: "ready", file_count: 10, total_chars: 5000, chunk_count: 40 },
          java: { topic: "java", name: "Java 并发", enabled: true, index_state: "building", file_count: 8, total_chars: 4000, chunk_count: 0 },
          agent: { topic: "agent", name: "Agent 工程", enabled: true, index_state: "queued", queue_position: 3, file_count: 5, total_chars: 2000, chunk_count: 0 },
          system_design: { topic: "system_design", name: "系统设计", enabled: true, index_state: "failed", file_count: 4, total_chars: 1000, chunk_count: 0 },
        },
        summary: { total_topics: 4, enabled_topics: 4, total_files: 27, total_chars: 12000, total_chunks: 40, total_evolutions: 0 },
      });
      return true;
    }
    if (path === "/api/interview/start-stream") {
      await sse(route, [
        {
          type: "pipeline_stage",
          stage: "retrieve",
          status: "ok",
          ts: 100,
          duration_ms: 420,
          detail: "向量索引准备中，本次仅用关键词检索",
          dense_chunks: 0,
          sparse_chunks: 6,
          sparse_only_chunks: 6,
          sparse_status: "degraded",
          sparse_failures: ["bm25_timeout"],
          dense_index_not_ready: true,
          rag_metrics: {
            relevance: 0.56,
            coverage: 0.72,
            diversity: 0.65,
            dense_chunks: 0,
            sparse_chunks: 6,
            sparse_only_chunks: 6,
            sparse_status: "degraded",
            sparse_failures: ["bm25_timeout"],
            dense_index_not_ready: true,
            chunk_details: [
              { score: 0.81, dense_score: null, sparse_score: 2.345, source: "java/aqs.md" },
            ],
          },
        },
        {
          type: "complete",
          data: {
            session_id: "hybrid-sess-1",
            mode: "topic_drill",
            topic: "java",
            questions: [{ id: 1, question: "AQS 的 CLH 队列如何唤醒后继节点？", difficulty: 3 }],
          },
        },
        { type: "done", terminal: "success" },
      ]);
      return true;
    }
    return false;
  });

  await page.goto("/training");
  await expect(page.getByText("可检索", { exact: true })).toBeVisible();
  await expect(page.getByText("准备中", { exact: true })).toBeVisible();
  await expect(page.getByText(/排队中/)).toBeVisible();
  await expect(page.getByText("失败", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "选择领域 Java 并发" }).click();
  await expect(page.getByText(/当前领域索引状态：准备中/)).toBeVisible();

  await page.getByRole("button", { name: "开始面试", exact: true }).click();
  await expect(page.getByText(/1 道题已准备就绪/)).toBeVisible();

  // Timeline and RAGMetricsPanel both show composition, degraded chip, and index rebuild warning even with BM25 hits
  await expect(page.getByText("向量 0 条 · 关键词 6 条 · 仅关键词 +6").first()).toBeVisible();
  await expect(page.getByText("关键词检索已降级").first()).toBeVisible();
  await expect(page.getByText("索引重建中").first()).toBeVisible();

  await page.getByRole("button", { name: /1 个片段/ }).click();
  await expect(page.getByText("java/aqs.md")).toBeVisible();
  await expect(page.getByText(/向量 — · 关键词 2\.345/)).toBeVisible();
  expect(errors).toEqual([]);
});

test("FE4-09 (JobPrep): 岗位训练保留检索组成与索引重建提示", async ({ page }) => {
  const errors = await setupMock(page, regularUser, async (route, path) => {
    if (path === "/api/job-targets") {
      await json(route, { items: [] });
      return true;
    }
    if (path === "/api/job-prep/preview") {
      await sse(route, [
        { type: "progress", message: "向量 5 条 · 关键词 4 条 · 仅关键词 +2 · 向量索引准备中，本次仅用关键词检索" },
        { type: "progress", message: "正在分析 JD..." },
        {
          type: "complete",
          data: {
            preview: {
              company: "Acme",
              position: "AI 后端工程师",
              role_summary: "负责 Agent 平台",
              focus_areas: [],
              prep_priorities: [],
              likely_question_groups: [],
              resume_alignment: { resume_used: false },
            },
          },
        },
        { type: "done", terminal: "success" },
      ]);
      return true;
    }
    return false;
  });

  await page.goto("/job-prep?new=1");
  await page.getByRole("textbox", { name: "岗位", exact: true }).fill("AI 后端工程师");
  await page.getByRole("textbox", { name: "岗位 JD", exact: true }).fill("负责 LLM Agent 平台、RAG 混合检索优化、FastAPI 微服务设计与线上可观测性建设，要求熟悉 Python 与 Qdrant。");
  await page.getByRole("button", { name: "分析岗位" }).click();

  await expect(page.getByText("负责 Agent 平台")).toBeVisible();
  await expect(page.getByText(/向量 5 条 · 关键词 4 条 · 仅关键词 \+2/)).toBeVisible();
  await expect(page.getByText("索引重建中", { exact: true })).toBeVisible();
  expect(errors).toEqual([]);
});

test("FE4-10: RAGDashboard 更新生产回放文案、按流水线严格分组、展示 dense/sparse 分数", async ({ page }) => {
  const errors = await setupMock(page, ownerUser, async (route, path) => {
    if (path === "/api/rag-eval/runs") {
      await json(route, [
        {
          id: 1,
          job_id: "j1",
          topic: "python",
          scope: "topic",
          n_questions: 20,
          k: 5,
          judge_mode: "standard",
          eval_kind: "frozen_retrieval",
          retrieval_mode: "production_replay",
          hit_at_k: 0.9,
          ndcg_at_k: 0.85,
          success_rate: 1.0,
          latency_p95_ms: 120,
          status: "completed",
          error: "",
          created_at: "2026-12-06T08:00:00Z",
          manifest: {
            comparison_signature: "sig-shared",
            state_stable: true,
            comparison_dimensions: {
              execution_profile: "healthy",
              lexical: { tokenizer_version: "v2", sparse_top_k: 5 },
            },
          },
        },
        {
          id: 2,
          job_id: "j2",
          topic: "python",
          scope: "topic",
          n_questions: 20,
          k: 5,
          judge_mode: "standard",
          eval_kind: "frozen_retrieval",
          retrieval_mode: "production_replay",
          hit_at_k: 0.92,
          ndcg_at_k: 0.87,
          success_rate: 1.0,
          latency_p95_ms: 115,
          status: "completed",
          error: "",
          created_at: "2026-12-06T07:00:00Z",
          manifest: {
            comparison_signature: "sig-shared",
            state_stable: true,
            comparison_dimensions: {
              execution_profile: "healthy",
              lexical: { tokenizer_version: "v2", sparse_top_k: 5 },
            },
          },
        },
        {
          id: 3,
          job_id: "j3",
          topic: "python",
          scope: "topic",
          n_questions: 20,
          k: 5,
          judge_mode: "standard",
          eval_kind: "frozen_retrieval",
          retrieval_mode: "production_replay",
          hit_at_k: 0.82,
          ndcg_at_k: 0.78,
          success_rate: 1.0,
          latency_p95_ms: 95,
          status: "completed",
          error: "",
          created_at: "2026-12-05T07:00:00Z",
          manifest: {
            comparison_signature: "sig-shared",
            state_stable: true,
            comparison_dimensions: {
              execution_profile: "healthy",
              lexical: { tokenizer_version: "none", sparse_top_k: 0 },
            },
          },
        },
      ]);
      return true;
    }
    if (path === "/api/interview/rag-metrics") {
      await json(route, [
        {
          id: 11,
          session_id: "sess-hybrid-01",
          topic: "python",
          stage: "question_gen",
          relevance: 0.62,
          coverage: 0.8,
          diversity: 0.7,
          chunk_count: 5,
          detail: {
            from_cache: false,
            dense_chunks: 4,
            sparse_chunks: 3,
            sparse_only_chunks: 1,
            sparse_status: "applied",
            chunk_details: [
              { score: 0.88, dense_score: 0.79, sparse_score: 1.92, source: "python/asyncio.md" },
            ],
          },
          created_at: "2026-12-06T08:30:00Z",
        },
        {
          id: 10,
          session_id: "sess-dense-00",
          topic: "python",
          stage: "question_gen",
          relevance: 0.58,
          coverage: 0.75,
          diversity: 0.68,
          chunk_count: 4,
          detail: {
            from_cache: false,
            dense_chunks: 4,
            sparse_chunks: 0,
            sparse_only_chunks: 0,
            sparse_status: "degraded",
            chunk_details: [],
          },
          created_at: "2026-12-05T08:30:00Z",
        },
      ]);
      return true;
    }
    return false;
  });

  await page.goto("/rag-dashboard");
  await expect(page.getByText(/向量\+关键词\(BM25\) 混合召回/)).toBeVisible();
  await expect(page.getByText(/当前有 1 组可比基线/)).toBeVisible();
  await expect(page.getByText("严格签名组 1")).toHaveCount(2);
  await expect(page.getByText("不可严格比较", { exact: true })).toHaveCount(1);
  await expect(page.getByText("向量+BM25 · v2 · k=5").first()).toBeVisible();
  await expect(page.getByText("纯向量").first()).toBeVisible();

  await expect(page.getByText(/混合检索：已生效 1 · 降级 1/)).toBeVisible();
  await expect(page.getByText("向量 4 · 关键词 3 (+1)")).toBeVisible();
  await expect(page.getByText("关键词检索已降级")).toBeVisible();

  await page.getByRole("button", { name: "片段 (1)" }).click();
  await expect(page.getByText("python/asyncio.md")).toBeVisible();
  await expect(page.getByText(/向量 0\.790 · 关键词 1\.920/)).toBeVisible();
  expect(errors).toEqual([]);
});

test("FE4-11 & FE4-14: Settings 支持 sparse_top_k 调参及 Embedding 渠道变更二次确认", async ({ page }) => {
  let savedTuning: any = null;
  let embeddingPutCount = 0;
  let storedChannels = [
    {
      id: "emb-1",
      name: "Primary Embed",
      backend: "api",
      api_base: "https://example.invalid/v1",
      api_model: "text-embedding-v3",
      keys: ["********"],
      enabled: true,
      priority: 1,
    },
  ];

  const errors = await setupMock(page, ownerUser, async (route, path) => {
    if (path === "/api/settings/ai/channels") {
      await json(route, {
        llm: { channels: [], health: [] },
        embedding: { channels: storedChannels, health: [] },
        reranker: { channels: [], health: [] },
      });
      return true;
    }
    if (path === "/api/settings/ai/channels/embedding" && route.request().method() === "PUT") {
      embeddingPutCount += 1;
      storedChannels = route.request().postDataJSON();
      await json(route, { ok: true });
      return true;
    }
    if (path === "/api/settings/ai/channels/health") {
      await json(route, { llm: [], embedding: [], reranker: [] });
      return true;
    }
    if (path === "/api/settings/tuning") {
      if (route.request().method() === "PUT") {
        savedTuning = route.request().postDataJSON();
        await json(route, { ok: true });
        return true;
      }
      await json(route, {
        values: {
          retrieval: { preset: "balanced", per_query_top_k: 5, sparse_top_k: 0, embed_concurrency: 3 },
        },
        presets: {},
      });
      return true;
    }
    if (path.startsWith("/api/admin/")) {
      await json(route, { items: [], total: 0 });
      return true;
    }
    return false;
  });

  await page.goto("/settings");
  await page.getByRole("button", { name: "高级" }).click();
  await expect(page.getByText(/默认 3/)).toBeVisible();
  const sparseInput = page.getByLabel("关键词召回条数 (0=关闭)");
  await expect(sparseInput).toHaveValue("0");
  await sparseInput.fill("6");
  await page.getByRole("button", { name: "保存", exact: true }).click();
  await expect.poll(() => savedTuning?.retrieval?.sparse_top_k).toBe(6);

  await page.locator("#channel-embedding-0-model").fill("text-embedding-v4");
  await page.getByRole("button", { name: "Save EMBEDDING Channels" }).click();

  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText(/内置知识库/)).toBeVisible();
  await dialog.getByRole("button", { name: "取消" }).click();
  await expect(dialog).toHaveCount(0);
  expect(embeddingPutCount).toBe(0);

  await page.getByRole("button", { name: "Save EMBEDDING Channels" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.getByRole("dialog").getByRole("button", { name: "确认保存" }).click();
  await expect.poll(() => embeddingPutCount).toBe(1);
  expect(storedChannels[0].api_model).toBe("text-embedding-v4");
  expect(errors).toEqual([]);
});

test("FE4-08, FE4-12, FE4-13: Diagnostics 自动按 ?request_id= 过滤错误并渲染检索健康、容错与种子重建", async ({ page }) => {
  const errorQueryIds: (string | null)[] = [];
  let rebuildSeedPayload: any = null;

  const errors = await setupMock(page, ownerUser, async (route, path, url) => {
    if (path === "/api/diagnostics/summary") {
      await json(route, {
        process: { git_sha: "abc12345", app_env: "prod", uptime_seconds: 3600, log_format: "json", memory: { rss_mb: 240, limit_mb: 576, used_pct: 41.7 } },
        disk: { free_bytes: 1024 * 1024 * 1024, used_pct: 30 },
        database: { files: {}, reclaimable_bytes: 0, rows: {} },
        maintenance: { interval_hours: 6 },
        channels: {},
        circuit_breakers: {},
        embedding_queue: { pending: 0, completed: 5, failed: 0 },
        cache: { backend: "redis", hits: 10, misses: 2 },
        index_cache: { cached: 4, keys: [] },
        vector_store: { backend: "qdrant", reachable: true, collections: [], needs_optimization: [] },
        rebuilds: { pending: 0, failed: 1, max_attempts: 5 },
        errors: { buffered: 1, capacity: 300, observed_total: 1, window_seconds: 3600, in_window: 1, by_level: { ERROR: 1 }, top_routes: [], by_type_lifetime: [], newest_ts: 1 },
        shared_seed: {
          shared_users: 12,
          legacy_users: 3,
          corpus_cache_bytes: 2 * 1024 * 1024,
          collections: [{ name: "kb_seed_python_abcd1234", topic_dir: "python", points: 1450 }],
        },
        lexical_cache: {
          error: "lexical subsystem unavailable",
        },
        embedding_runtime: {
          concurrency: 3,
          background_concurrency: 2,
          channel_concurrency: 3,
          user_concurrency: 2,
          embed_num_workers: 2,
          embed_batch_size: 16,
          effective_index_workers: 2,
          active: 1,
          background_active: 1,
          waiters: 0,
          recent_builds: [
            { id: 1, scope: "shared_seed", topic: "python", chunks: 1450, batches: 91, batch_size: 16, workers: 2, elapsed_ms: 4200, retries: 1, rate_limited_429: 1, channel: "dashscope", created_at: "2026-12-06T08:00:00Z" },
          ],
        },
      });
      return true;
    }
    if (path === "/api/diagnostics/errors") {
      const reqId = url.searchParams.get("request_id");
      errorQueryIds.push(reqId);
      await json(route, {
        items: reqId === "req-err-99" ? [{
          seq: 1,
          ts: 1733472000,
          ts_iso: "2026-12-06T08:00:00Z",
          level: "ERROR",
          logger_name: "uvicorn",
          message: "Qdrant batch upsert timed out",
          request_id: "req-err-99",
          user_id: "u1",
          route: "/api/knowledge/python/rebuild",
          method: "POST",
          stage: "bg:rebuild",
          status: 500,
          error_type: "TimeoutError",
          traceback_tail: "Traceback...",
          extra: {},
        }] : [],
        stats: {},
      });
      return true;
    }
    if (path === "/api/diagnostics/rebuilds") {
      await json(route, {
        items: [{
          user_id: "u1",
          topic: "python",
          reason: "upload",
          status: "failed",
          attempts: 5,
          last_error: "TimeoutError",
          updated_at: 1733472000,
          updated_at_iso: "2026-12-06T08:00:00Z",
          origin_request_id: "req-err-99",
        }],
        stats: { pending: 0, failed: 1, max_attempts: 5 },
      });
      return true;
    }
    if (path === "/api/diagnostics/rebuild-shared-seed" && route.request().method() === "POST") {
      rebuildSeedPayload = route.request().postDataJSON();
      await json(route, { status: "scheduled", topics: ["python"] });
      return true;
    }
    return false;
  });

  await page.goto("/diagnostics?request_id=req-err-99");
  await expect.poll(() => errorQueryIds[0]).toBe("req-err-99");
  await expect(page.getByPlaceholder("诊断号，例如 649c1b2812bc4510")).toHaveValue("req-err-99");
  await expect(page.getByText("Qdrant batch upsert timed out")).toBeVisible();

  const healthSection = page.getByRole("region", { name: "检索与共享种子健康" });
  await expect(healthSection).toBeVisible();
  await expect(healthSection.getByText("12 / 3")).toBeVisible();
  await expect(healthSection.getByText("共享内置", { exact: true })).toBeVisible();
  await expect(healthSection.getByText("1,450 点")).toBeVisible();
  await expect(healthSection.getByText("本节采集失败：lexical subsystem unavailable")).toBeVisible();
  await expect(healthSection.getByText("dashscope")).toBeVisible();
  await expect(healthSection.getByText("4200 ms")).toBeVisible();

  await healthSection.getByRole("button", { name: "重建内置知识库索引" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "确认重建" }).click();
  await expect.poll(() => rebuildSeedPayload).toEqual({ topic: null });
  expect(errors).toEqual([]);
});

test("FE4-16: 简历面试阶段检索时显示「正在查阅你的知识库…」且不暴露文件名", async ({ page }) => {
  await page.addInitScript(() => {
    const origFetch = window.fetch.bind(window);
    window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
      const urlStr = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      if (urlStr.includes("/api/interview/chat")) {
        const encoder = new TextEncoder();
        const stream = new ReadableStream({
          start(controller) {
            controller.enqueue(
              encoder.encode(`data: ${JSON.stringify({ type: "progress", message: "正在查阅你的知识库…" })}\n\n`),
            );
            (window as any).__releaseChatStream = () => {
              controller.enqueue(
                encoder.encode(
                  `data: ${JSON.stringify({
                    type: "complete",
                    data: {
                      session_id: "resume-sess-1",
                      message: "你在异步并发上是如何控制任务取消和背压的？",
                      phase: "technical",
                      progress: "3/5 技术考察",
                      is_finished: false,
                    },
                  })}\n\n`,
                ),
              );
              controller.enqueue(encoder.encode(`data: ${JSON.stringify({ type: "done", terminal: "success" })}\n\n`));
              controller.close();
            };
          },
        });
        return new Response(stream, {
          status: 200,
          headers: { "content-type": "text/event-stream" },
        });
      }
      return origFetch(input, init);
    };
  });

  const errors = await setupMock(page, regularUser, async (route, path) => {
    if (path === "/api/interview/session/resume-sess-1") {
      await json(route, {
        session_id: "resume-sess-1",
        mode: "resume",
        topic: "python",
        phase: "self_intro",
        progress: "2/5 自我介绍",
        transcript: [{ role: "assistant", content: "请先做一个简短的自我介绍。" }],
        resume_state: { phase: "self_intro", is_finished: false, recoverable: true },
        meta: {},
      });
      return true;
    }
    return false;
  });

  await page.goto("/interview/resume-sess-1");
  await expect(page.getByText("请先做一个简短的自我介绍。")).toBeVisible();
  await page.locator("textarea").fill("我主要负责 Python 高并发后端开发。");
  await page.getByRole("button", { name: "发送" }).click();

  await expect(page.getByRole("status").filter({ hasText: "正在查阅你的知识库…" })).toBeVisible();
  await page.evaluate(() => (window as any).__releaseChatStream?.());

  await expect(page.getByText("你在异步并发上是如何控制任务取消和背压的？")).toBeVisible();
  await expect(page.getByText("正在查阅你的知识库…")).toHaveCount(0);
  await expect(page.getByText(/\.md/)).toHaveCount(0);
  expect(errors).toEqual([]);
});
