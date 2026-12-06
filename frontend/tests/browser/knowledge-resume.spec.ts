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
    if (url.pathname === "/api/knowledge/rebuild-status") return json(route, { tasks: [] });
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

test("重建轮询在计时器重渲染期间保持稳定", async ({ page }) => {
  let statusReads = 0;
  await mock(page, async (route, path) => {
    if (path === "/api/knowledge/rebuild-status") {
      statusReads += 1;
      await json(route, { tasks: [{
        task_id: "rebuild:contract-user:redis",
        topic: "redis",
        label: "Redis index",
        state: "running",
        file_count: 1,
        started_at: Date.now() / 1000,
        progress_done: 0,
        progress_total: 1,
      }] });
      return true;
    }
    return false;
  });

  await page.goto("/knowledge");
  await page.waitForTimeout(1300); // allow the active-task clock to render at least once
  expect(statusReads).toBeLessThanOrEqual(2); // mount read + immediate poll start only
});

test("知识草稿保留编辑时版本：服务端追加后核心文件和高频题库均不可用旧稿覆盖", async ({ page }) => {
  let version = "v1";
  const writes: {path: string; body: any}[] = [];
  await mock(page, async (route, path) => {
    if (path === "/api/topics") { await json(route, { redis: { name: "Redis", icon: "Brain", enabled: true } }); return true; }
    if (path.endsWith("/core")) { await json(route, { files: [{ filename: "notes.md", content_loaded: false, version }] }); return true; }
    if (path.endsWith("/core/notes.md") || path.endsWith("/high_freq")) {
      if (route.request().method() === "PUT") writes.push({ path, body: route.request().postDataJSON() });
      await json(route, { content: `服务器知识 ${version}`, version }); return true;
    }
    if (path.endsWith("/stats")) { await json(route, { core_count: 1, high_freq_count: 0 }); return true; }
    return false;
  });
  await page.goto("/knowledge");
  await page.getByRole("heading", { name: "Redis", exact: true }).click();
  await expect(page).toHaveURL(/\/knowledge\?topic=redis/);
  await page.getByText("notes.md", { exact: true }).first().click();
  await page.locator("textarea").fill("未同步的核心笔记");
  await expect.poll(() => page.evaluate(() => JSON.parse(localStorage.getItem("draft:v2:contract-user:knowledge:core:redis") || "{}").value?.["notes.md"])).toEqual({ content: "未同步的核心笔记", baseVersion: "v1" });
  await page.getByRole("button", { name: "高频题库", exact: true }).click();
  await page.locator("textarea").fill("未同步的错题");
  await expect.poll(() => page.evaluate(() => JSON.parse(localStorage.getItem("draft:v2:contract-user:knowledge:hf:redis") || "{}").value)).toEqual({ content: "未同步的错题", baseVersion: "v1" });
  version = "v2"; // e.g. a drill's automatic writeback while the editor was closed
  await page.reload();
  await page.getByText("notes.md", { exact: true }).first().click();
  await expect(page.locator("textarea")).toHaveValue("未同步的核心笔记");
  await expect(page.getByRole("alert")).toContainText("服务器内容已更新");
  await expect(page.getByRole("button", { name: "保存", exact: true })).toBeDisabled();
  await page.getByRole("button", { name: "高频题库", exact: true }).click();
  await expect(page.locator("textarea")).toHaveValue("未同步的错题");
  await expect(page.getByRole("button", { name: "保存", exact: true })).toBeDisabled();
  expect(writes).toHaveLength(0);
  await page.getByRole("button", { name: "撤销修改" }).click();
  await expect(page.locator("textarea")).toHaveValue("服务器知识 v2");
  await page.locator("textarea").fill("服务器知识 v2 + 合并的错题");
  await page.getByRole("button", { name: "保存", exact: true }).click();
  await expect.poll(() => writes).toEqual([{ path: "/api/knowledge/redis/high_freq", body: { content: "服务器知识 v2 + 合并的错题", expected_version: "v2" } }]);
});

test("另一标签切换账户后不恢复前一用户或无主草稿，保存只使用当前编辑器的身份", async ({ page }) => {
  const b = { ...user, id: "another-user", name: "另一个用户" };
  const puts: {owner: string; body: any}[] = [];
  await mock(page, async (route, path) => {
    const owner = route.request().headers().authorization === "Bearer b-token" ? b : user;
    if (path === "/api/auth/me") { await json(route, owner); return true; }
    if (path === "/api/topics") { await json(route, { redis: { name: "Redis", icon: "Brain", enabled: true } }); return true; }
    if (path.endsWith("/high_freq")) {
      if (route.request().method() === "PUT") puts.push({ owner: owner.id, body: route.request().postDataJSON() });
      await json(route, { content: `服务器：${owner.id}`, version: "v1" }); return true;
    }
    return false;
  });
  await page.goto("/knowledge");
  await page.getByRole("heading", { name: "Redis", exact: true }).click();
  await page.getByRole("button", { name: "高频题库", exact: true }).click();
  await expect(page.locator("textarea")).toHaveValue("服务器：contract-user");
  await page.locator("textarea").fill("A 的私有草稿");
  await expect.poll(() => page.evaluate(() => localStorage.getItem("draft:v2:contract-user:knowledge:hf:redis"))).toContain("私有草稿");
  const other = await page.context().newPage();
  await other.goto("http://127.0.0.1:4188/version");
  await other.evaluate(b => {
    localStorage.setItem("knowledge:hf:redis", JSON.stringify({ value: "未归属的旧版草稿", savedAt: Date.now() }));
    localStorage.setItem("user", JSON.stringify(b)); localStorage.setItem("token", "b-token");
  }, b);
  // Storage events must take the old editor off the screen, not silently switch
  // the credential while leaving A's text in its textarea.
  await expect(page.getByRole("button", {name: "核心知识库", exact: true})).toHaveAttribute("data-active", "true");
  await page.getByRole("button", { name: "高频题库", exact: true }).click();
  await expect(page.locator("textarea")).toHaveValue("服务器：another-user");
  await page.locator("textarea").fill("B 的新内容");
  await page.getByRole("button", { name: "保存", exact: true }).click();
  await expect.poll(() => puts).toEqual([{ owner: b.id, body: {content: "B 的新内容", expected_version: "v1"} }]);
  expect(await page.evaluate(() => localStorage.getItem("knowledge:hf:redis"))).toContain("未归属");
});

test("知识库大卡片总览支持开关参与训练、筛选、批量操作及工作区往返", async ({ page }) => {
  const topicsState: Record<string, { name: string; icon: string; dir: string; enabled: boolean }> = {
    python: { name: "Python 核心", icon: "Terminal", dir: "python", enabled: true },
    java: { name: "Java 后端", icon: "Coffee", dir: "java", enabled: false },
  };
  const patchCalls: Array<{ key: string; body: any }> = [];
  const batchCalls: any[] = [];

  const buildOverview = () => ({
    topics: {
      python: {
        topic: "python", name: topicsState.python.name, icon: "Terminal", enabled: topicsState.python.enabled,
        file_count: 3, total_chars: 12500, chunk_count: 18, last_any_update_at: Date.now() - 60_000,
        last_evolved_at: Date.now() - 120_000, last_evolved_file: "自动沉淀.md", evolution_count: 2,
        last_high_freq_at: 0, high_freq_size: 120,
      },
      java: {
        topic: "java", name: topicsState.java.name, icon: "Coffee", enabled: topicsState.java.enabled,
        file_count: 1, total_chars: 2400, chunk_count: 4, last_any_update_at: Date.now() - 3600_000,
        last_evolved_at: 0, last_evolved_file: "", evolution_count: 0,
        last_high_freq_at: 0, high_freq_size: 0,
      },
    },
    summary: {
      total_topics: 2,
      enabled_topics: Object.values(topicsState).filter((t) => t.enabled).length,
      total_files: 4,
      total_chars: 14900,
      total_chunks: 22,
      total_evolutions: 2,
    },
  });

  const errors = await mock(page, async (route, path) => {
    const method = route.request().method();
    if (path === "/api/topics" && method === "GET") { await json(route, topicsState); return true; }
    if (path === "/api/knowledge/overview") { await json(route, buildOverview()); return true; }
    if (path === "/api/knowledge/chunk-counts") { await json(route, { counts: { python: 18, java: 4 }, total: 22 }); return true; }
    if (path === "/api/topics/enabled" && method === "PUT") {
      const body = route.request().postDataJSON();
      batchCalls.push(body);
      for (const k of Object.keys(topicsState)) topicsState[k].enabled = body.enabled;
      await json(route, { ok: true, topics: topicsState });
      return true;
    }
    if (path.startsWith("/api/topics/") && method === "PATCH") {
      const key = path.split("/").pop()!;
      const body = route.request().postDataJSON();
      patchCalls.push({ key, body });
      topicsState[key].enabled = body.enabled;
      await json(route, { ok: true, key, topic: topicsState[key] });
      return true;
    }
    if (path === "/api/knowledge/python/core") {
      await json(route, { files: [{ filename: "README.md", content: "# Python 协程", content_loaded: true, version: "v1" }] });
      return true;
    }
    if (path === "/api/knowledge/python/high_freq") {
      await json(route, { content: "## 1. GIL 全局解释器锁", mtime: Date.now(), version: "hf1" });
      return true;
    }
    if (path === "/api/knowledge/python/stats") {
      await json(route, buildOverview().topics.python);
      return true;
    }
    return false;
  });

  await page.goto("/knowledge");
  await expect(page.getByRole("heading", { name: "Python 核心" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Java 后端" })).toBeVisible();

  // Switch off Python via card switch -> PATCH called, filter updates
  const pySwitch = page.getByRole("switch", { name: "切换「Python 核心」参与训练状态" });
  await expect(pySwitch).toHaveAttribute("aria-checked", "true");
  await pySwitch.click();
  await expect.poll(() => patchCalls).toEqual([{ key: "python", body: { enabled: false } }]);
  await expect(page.getByRole("status")).toContainText("当前所有知识领域均已停用训练");

  // Filter to disabled vs enabled
  await page.getByRole("button", { name: "已启用 (0)" }).click();
  await expect(page.getByText("没有匹配当前筛选条件的知识领域")).toBeVisible();
  await page.getByRole("button", { name: "全部 (2)" }).click();

  // Batch enable all -> PUT /api/topics/enabled
  await page.getByRole("button", { name: "全部启用", exact: true }).click();
  await expect.poll(() => batchCalls).toEqual([{ enabled: true }]);
  await expect(page.getByRole("button", { name: "已启用 (2)" })).toBeVisible();

  // Enter workspace from card, preview high-freq Markdown, and return to overview
  await page.getByRole("heading", { name: "Python 核心" }).click();
  await expect(page).toHaveURL(/\/knowledge\?topic=python/);
  await page.getByRole("button", { name: "高频题库", exact: true }).click();
  await page.getByRole("button", { name: "预览排版" }).click();
  await expect(page.getByText("1. GIL 全局解释器锁")).toBeVisible();
  await page.getByRole("button", { name: /全部知识库/ }).click();
  await expect(page).toHaveURL(/\/knowledge$/);
  expect(errors).toEqual([]);
});

test("专项训练页面仅展示已启用训练的知识领域", async ({ page }) => {
  await mock(page, async (route, path) => {
    if (path === "/api/topics") {
      await json(route, {
        python: { name: "Python 核心", icon: "Terminal", enabled: true },
        java: { name: "Java 后端", icon: "Coffee", enabled: false },
      });
      return true;
    }
    if (path === "/api/resume/status") { await json(route, { has_resume: false }); return true; }
    if (path === "/api/profile") { await json(route, { topic_mastery: {}, weak_points: [] }); return true; }
    if (path === "/api/reviews/due") { await json(route, []); return true; }
    return false;
  });

  await page.goto("/training?mode=topic_drill");
  await expect(page.getByText("Python 核心", { exact: true })).toBeVisible();
  await expect(page.getByText("Java 后端", { exact: true })).toHaveCount(0);
  await expect(page.getByText("已隐藏 1 个未启用训练的领域")).toBeVisible();
});
