import { test, expect, type Page, type Route } from "@playwright/test";

const user = { id: "contract-user", name: "测试用户", email: "contract@example.invalid", is_owner: false };
const question = { id: 1, question: "解释幂等与重试的关系", difficulty: 3 };
const quality = { status: "degraded", reason: "validation_timeout" };
const result = { session_id: "contract-session", mode: "topic_drill", topic: "agent", total: 1, quality };
const session = { ...result, questions: [question], transcript: [], meta: { question_quality: quality } };
const topics = { agent: { name: "Agent 工程", icon: "Brain" } };
const profile = { topic_mastery: { agent: { score: 60, last_assessed: "2026-11-01" } }, stats: { total_sessions: 2, score_history: [] }, weak_points: [] };
const json = (route: Route, value: unknown) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(value) });
const sse = (route: Route, events: unknown[]) => route.fulfill({ status: 200, contentType: "text/event-stream", body: events.map(event => "data: " + JSON.stringify(event) + "\n\n").join("") });

test.afterEach(async ({ page }) => {
  // Route away while interception is active so final keepalive draft saves
  // finish before browser teardown removes its routes.
  if (!page.isClosed() && page.url().includes("/interview/")) {
    const history = page.getByRole("button", { name: "训练记录", exact: true });
    if (await history.isVisible()) {
      const saved = page.waitForResponse(response => response.url().includes("/progress"), { timeout: 3000 }).catch(() => null);
      await history.click();
      await saved;
    } else {
      // Mobile navigation lives in a drawer; keep the router active while the
      // session unmount flushes its draft.
      await page.getByRole("button", { name: "打开导航" }).click();
      const saved = page.waitForResponse(response => response.url().includes("/progress"), { timeout: 3000 }).catch(() => null);
      await page.getByRole("button", { name: "训练记录", exact: true }).click();
      await saved;
    }
  }
});

async function mock(page: Page, handler?: (route: Route, path: string) => Promise<boolean>) {
  await page.addInitScript(user => {
    localStorage.setItem("token", "contract-token");
    localStorage.setItem("user", JSON.stringify(user));
  }, user);
  await page.context().route("**/*", async route => {
    const url = new URL(route.request().url());
    if (url.hostname !== "127.0.0.1") return route.abort();
    if (!url.pathname.startsWith("/api/")) return route.continue();
    if (await handler?.(route, url.pathname)) return;
    if (url.pathname === "/api/auth/me") return json(route, user);
    if (url.pathname === "/api/topics") return json(route, topics);
    if (url.pathname === "/api/profile") return json(route, profile);
    if (url.pathname === "/api/resume/status") return json(route, { has_resume: false });
    if (url.pathname === "/api/interview/session/contract-session") return json(route, session);
    if (url.pathname.endsWith("/progress")) return json(route, { ok: true });
    if (url.pathname.endsWith("/activity")) return json(route, { ok: true });
    if (url.pathname.endsWith("/learning")) return json(route, { training_active_seconds: null, note: "", acknowledged: false });
    if (url.pathname === "/api/assistant/welcome") return json(route, { message: null });
    if (url.pathname === "/api/assistant/history") return json(route, { messages: [] });
    return json(route, []);
  });
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  return errors;
}

test("训练按最终 complete 进入会话，更新题目且保持降级提示", async ({ page }) => {
  const errors = await mock(page, async (route, path) => {
    if (path !== "/api/interview/start-stream") return false;
    await sse(route, [
      { type: "question", data: { ...question, question: "旧预览", id: "1" } },
      { type: "question_update", data: question },
      { type: "quality", data: quality },
      { type: "complete", data: result },
      { type: "done", terminal: "success" },
    ]);
    return true;
  });
  await page.goto("/training");
  await page.getByRole("button", { name: "选择领域 Agent 工程" }).click();
  await page.getByRole("button", { name: "开始面试", exact: true }).click();
  await expect(page.getByText("题组已保存，部分质量检查未通过")).toBeVisible();
  await expect(page.getByText("旧预览", { exact: true })).toHaveCount(0);
  await expect(page.getByText(/1 道题已准备就绪/)).toBeVisible();
  await page.getByRole("button", { name: /开始答题/ }).click();
  await expect(page).toHaveURL(/interview\/contract-session/);
  await expect(page.getByText(question.question, { exact: true })).toBeVisible();
  await expect(page.getByText("题组已保存，部分质量检查未通过")).toBeVisible();
  await page.reload();
  await expect(page.getByText("题组已保存，部分质量检查未通过")).toBeVisible();
  expect(errors).toEqual([]);
});

test("收到部分题目但缺少完成终态时不可进入训练", async ({ page }) => {
  await mock(page, async (route, path) => {
    if (path !== "/api/interview/start-stream") return false;
    await sse(route, [{ type: "question", data: question }]);
    return true;
  });
  await page.goto("/training");
  await page.getByRole("button", { name: "选择领域 Agent 工程" }).click();
  await page.getByRole("button", { name: "开始面试", exact: true }).click();
  await expect(page.getByText(/出题连接提前关闭/)).toBeVisible();
  await expect(page.getByRole("button", { name: /开始答题/ })).toHaveCount(0);
});

test("工作台在保存后显示就绪卡，手机任务先于累计指标", async ({ page }) => {
  let created = false;
  const errors = await mock(page, async (route, path) => {
    if (path === "/api/workspace") {
      await json(route, { topics, profile, target: null, targets: [], recent_sessions: [], plan: { id: "plan", minutes: 30, tasks: [{ id: "task", title: "Agent 工程 · 到期复习", reason: "上次训练需要继续巩固", status: created ? "in_progress" : "planned", session_id: created ? result.session_id : null, estimated_minutes: 30, kind: "topic_drill", topic: "agent" }] } });
      return true;
    }
    if (path === "/api/workspace/tasks/task/start") {
      created = true;
      await sse(route, [{ type: "pipeline_stage", stage: "generate", status: "start", ts: 1 }, { type: "quality", data: quality }, { type: "complete", data: result }, { type: "done", terminal: "success" }]);
      return true;
    }
    return false;
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/workspace");
  await expect(page.getByText("Agent 工程 · 到期复习", { exact: true })).toBeVisible();
  const taskY = await page.locator(".workspace-task").evaluate(el => el.getBoundingClientRect().top);
  const statsY = await page.locator(".workspace-metric-strip").evaluate(el => el.getBoundingClientRect().top);
  expect(taskY).toBeLessThan(statsY);
  await page.getByRole("button", { name: "开始今日训练" }).click();
  await expect(page.getByText("题组已保存，部分质量检查未通过")).toBeVisible();
  await page.getByRole("button", { name: "进入本次训练" }).click();
  await expect(page.getByText(question.question, { exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  expect(errors).toEqual([]);
});

test("助手展示工具失败及业务终态", async ({ page }) => {
  await mock(page, async (route, path) => {
    if (path !== "/api/assistant/chat") return false;
    await sse(route, [{ type: "tool_status", call_id: "call", tool: "check_profile", status: "failed", error: "tool_timeout" }, { type: "token", content: "暂时无法读取画像" }, { type: "done", terminal: "error", status: "failed" }]);
    return true;
  });
  await page.goto("/training");
  await page.locator('button[title^="拖动我"],button[aria-label="Open assistant"]').click();
  await page.getByRole("textbox", { name: "Assistant message" }).fill("查询画像");
  await page.getByRole("button", { name: "Send message" }).click();
  const card = page.getByRole("region", { name: "助手执行状态" });
  await expect(card.getByText("查询学习画像")).toBeVisible();
  await expect(card.getByText("本轮查询未完成", { exact: true })).toBeVisible();
  await expect(card.getByText("未完成", { exact: true })).toBeVisible();
});

test("助手创建训练后只回报一次真实会话回执", async ({ page }) => {
  const receipts: unknown[] = [];
  let starts = 0;
  const errors = await mock(page, async (route, path) => {
    if (path === "/api/assistant/chat") {
      await sse(route, [{ type: "tool_status", tool: "start_interview", call_id: "call", status: "completed" },
        { type: "action", action: "start_interview", action_id: "action", mode: "topic_drill", topic: "agent" },
        { type: "token", content: "正在为你准备训练" }, { type: "done", terminal: "success", status: "awaiting_action" }]);
      return true;
    }
    if (path === "/api/interview/start") { starts++; await json(route, session); return true; }
    if (path === "/api/assistant/actions/action/result") { receipts.push(route.request().postDataJSON()); await json(route, { status: "succeeded" }); return true; }
    return false;
  });
  await page.goto("/training");
  await page.locator('button[title^="拖动我"],button[aria-label="Open assistant"]').click();
  await page.getByRole("textbox", { name: "Assistant message" }).fill("开始训练");
  await page.getByRole("button", { name: "Send message" }).click();
  await expect(page).toHaveURL(/interview\/contract-session/);
  await expect(page.getByText(question.question, { exact: true })).toBeVisible();
  expect(starts).toBe(1);
  expect(receipts).toEqual([{ succeeded: true, session_id: result.session_id }]);
  expect(errors).toEqual([]);
});

test("自测默认隐藏解释，知识提示和答案可用键盘展开", async ({ page }) => {
  const card = { id: "card", topic: "agent", title: "可靠调用", knowledge: "知识提示专用文本", example: "示例专用文本", question: "如何安全重试？", answer: "答案专用文本", tags: [], source_refs: [{ filename: "notes.md" }] };
  await mock(page, async (route, path) => {
    if (path === "/api/knowledge-training/availability") { await json(route, { topics: { agent: { name: "Agent 工程", available: true, saved_count: 1, file_count: 1, chunk_count: 1 } } }); return true; }
    if (path === "/api/knowledge-training/cards/saved") { await json(route, { items: [card], total: 1 }); return true; }
    return false;
  });
  await page.goto("/knowledge-training");
  await page.getByRole("button", { name: /已保存/ }).first().click();
  await expect(page.getByText(card.question, { exact: true })).toBeVisible();
  await expect(page.getByText(card.knowledge, { exact: true })).toHaveCount(0);
  const hint = page.getByRole("button", { name: "展开知识提示" });
  await hint.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText(card.knowledge, { exact: true })).toBeVisible();
  await expect(page.getByText(card.answer, { exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "查看答案" }).click();
  await expect(page.getByText(card.answer, { exact: true })).toBeVisible();
});

test("训练入口不提前加载图表与 Markdown，短自测提交五题规格", async ({ page }) => {
  const loaded: string[] = [];
  page.on("request", request => loaded.push(request.url()));
  let count: number | undefined;
  await mock(page, async (route, path) => {
    if (path !== "/api/interview/start-stream") return false;
    count = route.request().postDataJSON().question_count;
    await sse(route, [{ type: "error", message: "模拟请求结束" }, { type: "done", terminal: "error" }]);
    return true;
  });
  await page.goto("/training");
  await expect(page.getByRole("button", { name: "选择领域 Agent 工程" })).toBeVisible();
  expect(loaded.filter(url => /\/(ChatBubble|LineChart|RadarChart|Graph)-/.test(url))).toEqual([]);
  await page.getByRole("button", { name: /短自测/ }).click();
  await page.getByRole("button", { name: "选择领域 Agent 工程" }).click();
  await page.getByRole("button", { name: "开始面试", exact: true }).click();
  await expect(page.getByText(/模拟请求结束/)).toBeVisible();
  expect(count).toBe(5);
});

test("工作台可重新进入离线期间生成的训练", async ({ page }) => {
  await mock(page, async (route, path) => {
    if (path === "/api/workspace") { await json(route, { topics, profile, target: null, targets: [], recent_sessions: [], plan: null }); return true; }
    if (path === "/api/training-runs") { await json(route, { items: [{ run_id: "run", kind: "interview", status: "succeeded", session_id: result.session_id, result, created_at: "2026-11-08" }] }); return true; }
    return false;
  });
  await page.goto("/workspace");
  await page.getByRole("button", { name: "刷新工作台" }).click();
  await page.getByRole("link", { name: "打开训练记录" }).click();
  await expect(page.getByText(question.question, { exact: true })).toBeVisible();
});

test("准备回放显示保存的修正题组，刷新失败可重试且不触发生成", async ({ page }, testInfo) => {
  let starts = 0;
  let reads = 0;
  let fail = false;
  const run = { run_id: "replay-run", kind: "interview", status: "succeeded", session_id: result.session_id,
    result: { ...result, artifact_digest: "a".repeat(64) }, created_at: "2026-11-08", attempt: 2 };
  const errors = await mock(page, async (route, path) => {
    if (route.request().method() === "POST" && /start|retry/.test(path)) starts++;
    if (path === "/api/workspace") { await json(route, { topics, profile, target: null, targets: [], recent_sessions: [], plan: null }); return true; }
    if (path === "/api/training-runs") { await json(route, { items: [run] }); return true; }
    if (path.endsWith("/replay")) {
      reads++;
      if (fail) { fail = false; await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "记录读取失败，请重试" }) }); }
      else await json(route, { run, attempt: 2, cursor: 12, reset: true, events: [{ type: "question", data: { ...question, question: "过时预览" } }],
        snapshot: { questions: [question], quality, stages: { generate: { stage: "generate", status: "ok", ts: 1, duration_ms: 1500 } } } });
      return true;
    }
    return false;
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/workspace");
  const toggle = page.getByRole("button", { name: "查看准备过程" });
  await toggle.focus();
  await page.keyboard.press("Enter");
  const replay = page.getByRole("region", { name: "准备过程回放" });
  await expect(replay.getByText("最终题组", { exact: true })).toBeVisible();
  await expect(replay.getByText(question.question, { exact: true })).toBeVisible();
  await expect(replay.getByText(/第 2 次准备/)).toBeVisible();
  await expect(replay.getByText("等待中", { exact: true })).toHaveCount(0);
  await expect(replay.getByText("瓶颈", { exact: true })).toHaveCount(0);
  await expect(page.getByText("过时预览", { exact: true })).toHaveCount(0);
  await replay.getByText("记录校验信息", { exact: true }).click();
  await expect(replay.getByText(/SHA-256:/)).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("training-replay-mobile.png"), fullPage: true });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  fail = true;
  await replay.getByRole("button", { name: "刷新记录" }).click();
  await expect(replay.getByRole("alert")).toContainText("记录读取失败");
  await replay.getByRole("button", { name: "刷新记录" }).click();
  await expect(replay.getByText(question.question, { exact: true })).toBeVisible();
  expect(reads).toBe(3);
  expect(starts).toBe(0);
  expect(errors).toEqual([]);
});

test("快照替换过期预览，完成态采用已保存题组", async ({ page }) => {
  await mock(page, async (route, path) => {
    if (path !== "/api/interview/start-stream") return false;
    await sse(route, [
      { type: "question", data: { ...question, id: 99, question: "上次失败的预览" } },
      { type: "snapshot", event_seq: 20, attempt: 2, data: { questions: [question], stages: {} } },
      { type: "complete", data: { ...result, questions: [question] } },
      { type: "done", terminal: "success" },
    ]);
    return true;
  });
  await page.goto("/training");
  await page.getByRole("button", { name: "选择领域 Agent 工程" }).click();
  await page.getByRole("button", { name: "开始面试", exact: true }).click();
  await expect(page.getByText(/1 道题已准备就绪/)).toBeVisible();
  await expect(page.getByText("上次失败的预览", { exact: true })).toHaveCount(0);
});

test("复盘笔记明确确认、失败保留草稿且可重新加载", async ({ page }, testInfo) => {
  let saved = { note: "", acknowledged: false, training_active_seconds: 135 };
  let fail = true;
  const errors = await mock(page, async (route, path) => {
    if (path === "/api/interview/review/contract-session") {
      await json(route, { ...session, review: "本次评分", scores: [{ question_id: 1, score: 6, assessment: "需要说明请求唯一标识" }], overall: { avg_score: 6, summary: "练习结果" } }); return true;
    }
    if (path.endsWith("/learning")) { await json(route, saved); return true; }
    if (path.endsWith("/reflection")) {
      if (fail) { fail = false; await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "稍后重试" }) }); }
      else { saved = { ...saved, ...route.request().postDataJSON() }; await json(route, saved); }
      return true;
    }
    return false;
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/review/contract-session");
  const card = page.getByRole("region", { name: "本次复盘笔记" });
  await expect(card.getByText(/2.3 分钟/)).toBeVisible();
  await card.getByRole("textbox", { name: "复盘笔记" }).fill("下次补充幂等键和事务边界");
  await card.getByRole("checkbox").check();
  await card.getByRole("button", { name: "保存复盘" }).click();
  await expect(card.getByRole("alert")).toContainText("稍后重试");
  await expect(card.getByRole("textbox")).toHaveValue("下次补充幂等键和事务边界");
  await card.getByRole("button", { name: "保存复盘" }).click();
  await expect(card.getByRole("status")).toContainText("复盘已保存");
  await page.reload();
  await expect(card.getByRole("textbox")).toHaveValue(saved.note);
  await expect(card.getByRole("checkbox")).toBeChecked();
  await card.scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath("reflection-mobile.png") });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  expect(errors).toEqual([]);
});

test("薄弱点展示逐题证据，纠错后可恢复且保持原始评分", async ({ page }, testInfo) => {
  const point = { id: "wp", point: "幂等边界理解不足", topic: "agent", review_status: "accepted", evidence: [{ observed_at: "2026-11-08", session_id: "contract-session", point: "幂等边界理解不足", match_method: "substring", questions: [{ question_id: 1, score: 4, difficulty: 3, assessment: "遗漏并发重复请求" }] }] };
  await mock(page, async (route, path) => {
    if (path === "/api/profile") { await json(route, { ...profile, weak_points: [point] }); return true; }
    if (path === "/api/profile/weak-points/wp/review") { point.review_status = route.request().postDataJSON().disputed ? "disputed" : "accepted"; await json(route, point); return true; }
    if (path === "/api/learning/summary") { await json(route, { completed_sessions: 2, reflected_sessions: 1, repractice_sessions: 1, observed_sessions: 1, training_active_seconds: 135 }); return true; }
    return false;
  });
  await page.goto("/profile");
  await page.getByText("查看依据与纠错", { exact: true }).click();
  await expect(page.getByText(/题目 1 · 4\/10/)).toBeVisible();
  await page.getByRole("button", { name: "标记这条判断不准确" }).click();
  await expect.poll(() => point.review_status).toBe("disputed");
  await page.getByText("查看依据与纠错", { exact: true }).click();
  await page.getByRole("button", { name: "恢复此项训练建议" }).click();
  await expect.poll(() => point.review_status).toBe("accepted");
  expect(point.evidence[0].questions[0].score).toBe(4);
  await expect(page.getByRole("region", { name: "学习闭环记录" })).toBeVisible();
  await page.getByRole("region", { name: "学习闭环记录" }).scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath("learning-profile.png") });
});

test("活动时间不把空闲或后台页面计算为学习", async ({ page }) => {
  const samples: { active_ms: number }[] = [];
  await page.clock.install();
  await mock(page, async (route, path) => {
    if (path.endsWith("/activity")) { samples.push(route.request().postDataJSON()); await json(route, { ok: true }); return true; }
    return false;
  });
  await page.goto("/interview/contract-session");
  await expect(page.getByText(question.question, { exact: true })).toBeVisible();
  await page.clock.runFor(20000);
  expect(samples).toEqual([]);
  await page.evaluate(() => {
    document.hasFocus = () => true;
    window.dispatchEvent(new Event("pointerdown"));
  });
  await page.clock.runFor(25000);
  await expect.poll(() => samples.length).toBeGreaterThan(0);
  expect(samples.every(sample => sample.active_ms > 0 && sample.active_ms <= 15000)).toBe(true);
  await page.evaluate(() => {
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await page.clock.runFor(20000); // allow the final visible bucket to flush
  const count = samples.length;
  await page.clock.runFor(90000);
  expect(samples).toHaveLength(count);
});

test("模型容量只配置一次并保留密钥，供应商参数按需展开", async ({ page }, testInfo) => {
  let stored: any = { id: "primary", name: "Primary", model: "configured-model", api_base: "https://provider.invalid/v1", keys: ["********"], enabled: true, priority: 1, context_window: 200000, max_output_tokens: 80000, temperature: null };
  let submitted: any;
  const errors = await mock(page, async (route, path) => {
    if (path === "/api/auth/me") { await json(route, { ...user, is_owner: true }); return true; }
    if (path === "/api/settings/ai/channels") { await json(route, { llm: { channels: [stored], health: [], defaults: { context_window: 1000000, max_output_tokens: 128000, temperature: null } }, embedding: { channels: [], health: [] }, reranker: { channels: [], health: [] } }); return true; }
    if (path === "/api/settings/ai/channels/llm") { submitted = route.request().postDataJSON(); stored = submitted[0]; await json(route, { ok: true }); return true; }
    if (path === "/api/settings/ai/channels/health") { await json(route, { llm: [], embedding: [], reranker: [] }); return true; }
    if (path === "/api/settings/tuning") { await json(route, { values: { retrieval: { preset: "balanced" } }, presets: {} }); return true; }
    if (path === "/api/admin/users" || path === "/api/admin/audit") { await json(route, { items: [], total: 0 }); return true; }
    return false;
  });
  await page.addInitScript(() => {
    const current = JSON.parse(localStorage.getItem("user") || "{}");
    localStorage.setItem("user", JSON.stringify({ ...current, is_owner: true }));
  });
  await page.goto("/settings");
  await expect(page.getByLabel("上下文容量（tokens）")).toHaveValue("200000");
  await expect(page.getByText("Tier", { exact: true })).toHaveCount(0);
  await expect(page.getByText("默认上下文窗口（兜底）", { exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "采用 1M / 128K 能力配置" }).click();
  await page.getByText("供应商可选参数与能力", { exact: true }).click();
  await page.getByLabel("Reasoning effort（可留空）").fill("adaptive");
  await page.getByRole("button", { name: "Save LLM Channels" }).click();
  await expect.poll(() => submitted?.[0]?.context_window).toBe(1000000);
  expect(submitted[0].max_output_tokens).toBe(128000);
  expect(submitted[0].reasoning_effort).toBe("adaptive");
  expect(submitted[0].keys).toEqual(["********"]);
  for (const key of ["tier", "timeout", "max_tokens"]) expect(submitted[0]).not.toHaveProperty(key);
  await page.reload();
  await expect(page.getByLabel("最大输出（tokens）")).toHaveValue("128000");
  await page.getByLabel("上下文容量（tokens）").scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath("model-settings.png") });
  expect(errors).toEqual([]);
});
