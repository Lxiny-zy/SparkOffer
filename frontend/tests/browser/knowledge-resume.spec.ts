import { test, expect, type Page, type Route } from "@playwright/test";

const user = { id: "contract-user", name: "测试用户", email: "contract@example.invalid", is_owner: false };
const json = (route: Route, value: unknown) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(value) });
const sse = (route: Route, events: unknown[]) => route.fulfill({ status: 200, contentType: "text/event-stream", body: events.map(event => "data: " + JSON.stringify(event) + "\n\n").join("") });

const stats = { cards: 0, known: 0, due: 0 };
const binding = { topic: "redis", topic_name: "Redis", filename: "README.md", header_path: "ZSet 与跳表", score: 9 };
const index = {
  version: 1,
  resume: { filename: "cv.pdf", sha256: "sha", chars: 1200 },
  candidate_summary: "后端工程师，做过高并发排行榜。",
  target_roles: ["后端开发"],
  binding_method: "verified",
  warnings: [],
  stats: { anchors: 1, points: 2, bound_points: 1, gap_points: 1, bound_sections: 1, topics: { redis: { name: "Redis", points: 1 } } },
  card_totals: stats,
  anchors: [{
    id: "a-1", title: "排行榜服务", kind: "project", evidence: "使用 Redis ZSet 实现实时排行榜",
    points: [
      { id: "p-zset", name: "Redis ZSet 跳表", priority: "high", why: "简历亮点必问", keywords: ["ZSet"], bindings: [binding], binding_method: "verified", card_stats: stats },
      { id: "p-kafka", name: "Kafka 消费语义", priority: "low", why: "消息队列", keywords: ["Kafka"], bindings: [], binding_method: "none", card_stats: stats },
    ],
  }],
};
const state = {
  resume: { filename: "cv.pdf" },
  build: { status: "succeeded", error: "", started_at: null },
  built_at: "2026-11-29T08:00:00+00:00",
  stale: { resume_changed: false, knowledge_changed: true },
  index,
};
const card = {
  id: "kt-zset", topic: "redis", title: "ZSet 为什么用跳表", knowledge: "- 跳表支持范围查询。", example: "`ZADD rank 1 a`",
  question: "你在排行榜服务里为什么选 ZSet？", answer: "**结论**：范围查询 O(logN)。", tags: [], source_refs: [{ filename: "README.md", header_path: "ZSet 与跳表" }],
  resume_link: { anchor_id: "a-1", anchor_title: "排行榜服务", point_id: "p-zset", point_name: "Redis ZSet 跳表", priority: "high" },
};

async function mock(page: Page, handler: (route: Route, path: string) => Promise<boolean>) {
  await page.addInitScript(user => {
    localStorage.setItem("token", "contract-token");
    localStorage.setItem("user", JSON.stringify(user));
  }, user);
  await page.context().route("**/*", async route => {
    const url = new URL(route.request().url());
    if (url.hostname !== "127.0.0.1") return route.abort();
    if (url.pathname === "/version") return json(route, { git_sha: "browser-contract" });
    if (!url.pathname.startsWith("/api/")) return route.continue();
    if (await handler(route, url.pathname)) return;
    if (url.pathname === "/api/auth/me") return json(route, user);
    if (url.pathname === "/api/knowledge-training/availability") return json(route, { topics: { redis: { name: "Redis", available: true, file_count: 1, chunk_count: 1 } } });
    if (url.pathname === "/api/assistant/welcome") return json(route, { message: null });
    if (url.pathname === "/api/assistant/history") return json(route, { messages: [] });
    return json(route, []);
  });
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  return errors;
}

test("聚合模式展示简历索引、标出缺口，并按所选知识点生成简历卡片", async ({ page }, testInfo) => {
  let payload: any;
  const errors = await mock(page, async (route, path) => {
    if (path === "/api/knowledge-training/resume-index") { await json(route, state); return true; }
    if (path === "/api/knowledge-training/resume-cards") {
      payload = route.request().postDataJSON();
      await sse(route, [{ type: "card", data: card }, { type: "complete", data: { cards: [card], total: 1, seed: "s", points: [] } }, { type: "done", terminal: "success" }]);
      return true;
    }
    return false;
  });
  await page.goto("/knowledge-training");
  await page.getByRole("button", { name: /聚合/ }).click();

  await expect(page.getByText("排行榜服务", { exact: true })).toBeVisible();
  await expect(page.getByText("知识库缺口", { exact: true }).first()).toBeVisible();
  await expect(page.getByText(/知识库内容有变化/)).toBeVisible();
  // Gap rows are not selectable scopes; they offer an AI supplement action instead.
  await expect(page.getByRole("button", { name: /^Kafka 消费语义/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "AI 补写：Kafka 消费语义" })).toBeEnabled();
  await expect(page.getByLabel("Knowledge topic")).toHaveCount(0);

  await page.getByRole("button", { name: /Redis ZSet 跳表/ }).click();
  await page.getByRole("button", { name: "生成简历卡片" }).click();

  await expect(page.getByText(card.question, { exact: true })).toBeVisible();
  await expect(page.getByText(/简历 · 排行榜服务 → Redis ZSet 跳表/)).toBeVisible();
  expect(payload).toMatchObject({ anchor_id: "a-1", point_id: "p-zset" });

  await page.getByRole("button", { name: "简历索引" }).click();
  await expect(page.getByRole("button", { name: /返回本轮卡片/ })).toBeVisible();

  await page.setViewportSize({ width: 390, height: 844 });
  await page.screenshot({ path: testInfo.outputPath("resume-index-mobile.png"), fullPage: true });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  expect(errors).toEqual([]);
});

test("缺口知识点可单独 AI 补写，完成后显示补写徽标并可出卡", async ({ page }) => {
  let supplementBody: any;
  let supplemented = false;
  const filled = {
    ...state,
    stale: { resume_changed: false, knowledge_changed: false },
    index: {
      ...index,
      binding_method: "mixed",
      stats: { ...index.stats, bound_points: 2, gap_points: 0, topics: { ...index.stats.topics, resume_gaps: { name: "简历补充知识", points: 1 } } },
      anchors: [{
        ...index.anchors[0],
        points: [
          index.anchors[0].points[0],
          {
            ...index.anchors[0].points[1],
            binding_method: "ai_supplement",
            bindings: [{ topic: "resume_gaps", topic_name: "简历补充知识", filename: "p-kafka.md", header_path: "Kafka 消费语义 > 核心概念", score: 0 }],
          },
        ],
      }],
    },
  };
  const errors = await mock(page, async (route, path) => {
    if (path === "/api/knowledge-training/resume-index") { await json(route, supplemented ? filled : state); return true; }
    if (path === "/api/knowledge-training/resume-index/supplement") {
      supplementBody = route.request().postDataJSON();
      supplemented = true;
      await sse(route, [
        { type: "progress", message: "正在补写知识笔记…" },
        { type: "complete", data: { written: ["p-kafka"], failed: [], stats: filled.index.stats } },
        { type: "done", terminal: "success" },
      ]);
      return true;
    }
    return false;
  });
  await page.goto("/knowledge-training");
  await page.getByRole("button", { name: /聚合/ }).click();
  await expect(page.getByRole("button", { name: /AI 补写缺口（1）/ })).toBeVisible();

  await page.getByRole("button", { name: "AI 补写：Kafka 消费语义" }).click();

  await expect(page.getByText("AI 补写", { exact: true })).toBeVisible();
  expect(supplementBody).toEqual({ point_ids: ["p-kafka"] });
  await expect(page.getByRole("button", { name: /^.*Kafka 消费语义.*简历补充知识/ })).toBeEnabled();
  await expect(page.getByRole("button", { name: /AI 补写缺口/ })).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("聚合模式无简历时只提供上传入口，构建按钮不可用", async ({ page }) => {
  await mock(page, async (route, path) => {
    if (path === "/api/knowledge-training/resume-index") {
      await json(route, { resume: null, build: { status: "idle", error: "", started_at: null }, built_at: null, stale: { resume_changed: false, knowledge_changed: false }, index: null });
      return true;
    }
    return false;
  });
  await page.goto("/knowledge-training");
  await page.getByRole("button", { name: /聚合/ }).click();
  await expect(page.getByText(/先上传一份文字版 PDF 简历/)).toBeVisible();
  await expect(page.getByRole("button", { name: "构建索引" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "上传简历" })).toBeEnabled();
});
