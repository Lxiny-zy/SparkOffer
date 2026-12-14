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

test("复练只需所选重点，历史无引用且难度不同也能对照", async ({ page }, testInfo) => {
  let payload: any;
  const score = { question_id: 1, score: 6, assessment: "需要说明并发冲突", improvement: "补充唯一约束冲突后的返回策略" };
  const target = { point: "并发幂等处理", baseline_session_id: "baseline" };
  const errors = await mock(page, async (route, path) => {
    if (path === "/api/interview/start-stream") { payload = route.request().postDataJSON(); await sse(route, [{ type: "complete", data: { ...result, questions: [question] } }, { type: "done", terminal: "success" }]); return true; }
    if (path === "/api/interview/review/contract-session") { await json(route, { ...session, review: "复盘", scores: [score], overall: { avg_score: 6 }, answers: [{ question_id: 1, answer: "使用唯一约束" }], meta: { ...session.meta, practice_target: target } }); return true; }
    if (path.endsWith("/comparison")) { await json(route, { target, note: "题目和难度可能不同，可以结合两次回答与点评查看变化。", baseline_available: true,
      before: [{ question: { ...question, question: "上次的幂等问题", difficulty: 2 }, answer: "上次只说明缓存查重", score: { score: 4, assessment: "需要考虑并发请求" } }],
      after: [{ question, answer: "使用唯一约束", score }] }); return true; }
    return false;
  });
  await page.goto("/training?mode=topic_drill&topic=agent&weak_point_id=point-1");
  await expect(page.getByText(/定向复练：/)).toBeVisible();
  await page.getByRole("button", { name: "开始面试", exact: true }).click();
  await expect(page.getByRole("button", { name: /开始答题/ })).toBeVisible();
  expect(payload.weak_point_id).toBe("point-1"); expect(payload).not.toHaveProperty("observation_version");
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/review/contract-session");
  const comparison = page.getByRole("region", { name: "定向复练对照" });
  await expect(comparison.getByText("本次复练：并发幂等处理")).toBeVisible();
  await comparison.locator("summary").filter({ hasText: "上次的幂等问题" }).click();
  await comparison.locator("summary").filter({ hasText: question.question }).click();
  await expect(comparison.getByText("上次只说明缓存查重", { exact: true })).toBeVisible();
  await expect(comparison.getByText("使用唯一约束", { exact: true })).toBeVisible();
  await expect(comparison.getByText(/补充唯一约束冲突后的返回策略/)).toBeVisible();
  await expect(comparison.getByText(/同规则|引用已核对|缺少.*评分/)).toHaveCount(0);
  await page.screenshot({ path: testInfo.outputPath("practice-simple-mobile.png"), fullPage: true });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  expect(errors).toEqual([]);
});

test("助手历史执行记录刷新后可查看，失败查询按当前资料重试", async ({ page }) => {
  let retries = 0;
  const turn = { turn_id: "assistant-history", status: "failed", created_at: "2026-11-08 10:00:00" };
  await mock(page, async (route, path) => {
    if (path === "/api/assistant/turns") { await json(route, { items: [turn] }); return true; }
    if (path === "/api/assistant/turns/assistant-history") { await json(route, { ...turn, steps: [{ step_id: "1:call", tool: "check_profile", effect: "read", status: "failed", duration_ms: 100, argument_fields: [], result: { ok: false } }], attempts: [] }); return true; }
    if (path.endsWith("/retry")) { retries++; await json(route, { turn_id: "assistant-new", status: "completed", steps: [{ step_id: "retry", tool: "check_profile", effect: "read", status: "completed", argument_fields: [], duration_ms: 5, result: { ok: true, data: "本次重新读取的画像" } }], attempts: [] }); return true; }
    return false;
  });
  await page.goto("/training"); await page.reload();
  await page.locator('button[title^="拖动我"],button[aria-label="Open assistant"]').click();
  await page.getByText("已保存的助手执行记录", { exact: true }).click();
  await page.getByRole("button", { name: /2026-11-08 10:00:00/ }).click();
  await page.getByRole("button", { name: "按当前资料重新查询" }).click();
  await page.getByText("查看当时的查询结果", { exact: true }).click();
  await expect(page.getByText("本次重新读取的画像", { exact: true })).toBeVisible();
  expect(retries).toBe(1);
});

test("没有活动任务时准备列表停止固定轮询", async ({ page }) => {
  let reads = 0;
  await mock(page, async (route, path) => {
    if (path === "/api/workspace") { await json(route, { topics, profile, target: null, targets: [], recent_sessions: [], plan: null }); return true; }
    if (path === "/api/training-runs") { reads++; await json(route, { items: [{ run_id: "finished", kind: "interview", status: "succeeded", session_id: result.session_id, result }] }); return true; }
    return false;
  });
  await page.goto("/workspace");
  await expect(page.getByRole("link", { name: "打开训练记录" })).toBeVisible();
  const initial = reads;
  await page.waitForTimeout(5500);
  expect(reads).toBe(initial);
});

test("评测报告本地导入并区分计划与真实运行", async ({ page }) => {
  await mock(page, async (route, path) => {
    if (path === "/api/auth/me") { await json(route, { ...user, is_owner: true }); return true; }
    if (path === "/api/diagnostics/summary") { await json(route, {}); return true; }
    if (path === "/api/diagnostics/errors" || path === "/api/diagnostics/rebuilds") { await json(route, { items: [], stats: {} }); return true; }
    return false;
  });
  await page.addInitScript(user => localStorage.setItem("user", JSON.stringify({ ...user, is_owner: true })), user);
  await page.goto("/diagnostics");
  const panel = page.getByRole("region", { name: "评分方案对照" });
  const report = { schema: "assessment-benchmark-v2", case_ids: ["case-1"], annotation_status: "authored_examples_pending_human_review", live_execution: false, policy: "batch-feedback", split: "development", dataset_hash: "frozen-hash" };
  await panel.locator('input[type="file"]').setInputFiles({ name: "plan.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(report)) });
  await expect(panel.getByText(/仅执行计划/)).toBeVisible();
  await expect(panel.getByText(/未形成同口径/)).toBeVisible();
  await panel.locator('input[type="file"]').setInputFiles({ name: "bad.json", mimeType: "application/json", buffer: Buffer.from('{"schema":"unknown"}') });
  await expect(panel.getByRole("alert")).toContainText("报告格式不正确");
});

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
    if (url.pathname === "/version") return json(route, { git_sha: "browser-contract" });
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

test("训练启动丢线重载复用同一 request_key，输入变化后创建新幂等键", async ({ page }) => {
  const requests: any[] = [];
  const errors = await mock(page, async (route, path) => {
    if (path !== "/api/interview/start-stream") return false;
    const payload = route.request().postDataJSON();
    requests.push(payload);
    if (requests.length < 3) {
      await sse(route, [{ type: "question", data: question }]); // server commits run; client loses terminal frame
    } else {
      await sse(route, [
        { type: "complete", data: { ...result, questions: [question] } },
        { type: "done", terminal: "success" },
      ]);
    }
    return true;
  });

  await page.goto("/training");
  await page.getByRole("button", { name: "选择领域 Agent 工程" }).click();
  await page.getByRole("button", { name: "开始面试", exact: true }).click();
  await expect(page.getByText(/连接提前关闭/)).toBeVisible();
  await page.reload();
  await page.getByRole("button", { name: "选择领域 Agent 工程" }).click();
  await page.getByRole("button", { name: "开始面试", exact: true }).click();
  await expect(page.getByText(/连接提前关闭/)).toBeVisible();

  await page.getByRole("button", { name: /短自测.*5 题/ }).click();
  await page.getByRole("button", { name: "开始面试", exact: true }).click();
  await expect(page.getByText(/1 道题已准备就绪/)).toBeVisible();

  expect(requests).toHaveLength(3);
  expect(requests[0]).toEqual(requests[1]);
  expect(requests[0].request_key).toBe(requests[1].request_key);
  expect(requests[2].request_key).not.toBe(requests[1].request_key);
  expect(requests[2].question_count).toBe(5);
  expect(errors).toEqual([]);
});

test("岗位训练重载后复用 pending request key 与已提交的 target version", async ({ page }) => {
  const jd = "负责 LLM Agent 平台、RAG 混合检索优化、FastAPI 微服务设计与线上可观测性建设，要求熟悉 Python 与 Qdrant。";
  let target: any = null;
  const startRequests: any[] = [];
  const errors = await mock(page, async (route, path) => {
    if (path === "/api/job-targets" && route.request().method() === "POST") {
      target = { ...route.request().postDataJSON(), id: "target-retry", version: 7, status: "active", is_current: 0, updated_at: "2026-12-12T00:00:00Z" };
      await json(route, target);
      return true;
    }
    if (path === "/api/job-targets" && route.request().method() === "GET") {
      await json(route, { items: target ? [target] : [] });
      return true;
    }
    if (path === "/api/job-targets/target-retry") { await json(route, target); return true; }
    if (path === "/api/job-prep/preview") {
      await sse(route, [
        { type: "complete", data: { preview: { company: null, position: "AI 后端工程师", role_summary: "负责 Agent 平台", focus_areas: [], likely_question_groups: [] } } },
        { type: "done", terminal: "success" },
      ]);
      return true;
    }
    if (path === "/api/job-prep/start") {
      startRequests.push(route.request().postDataJSON());
      if (startRequests.length === 1) {
        await sse(route, [{ type: "error", message: "模拟连接中断" }, { type: "done", terminal: "error" }]);
      } else {
        await sse(route, [
          { type: "complete", data: { ...result, mode: "jd_prep", session_id: "jd-retry-session" } },
          { type: "done", terminal: "success" },
        ]);
      }
      return true;
    }
    return false;
  });

  await page.goto("/job-prep?new=1");
  await page.getByRole("textbox", { name: "岗位", exact: true }).fill("AI 后端工程师");
  await page.getByRole("textbox", { name: "岗位 JD", exact: true }).fill(jd);
  await page.getByRole("button", { name: "分析岗位" }).click();
  await expect(page.getByText("负责 Agent 平台")).toBeVisible();
  await page.getByRole("button", { name: "开始定向训练" }).click();
  await expect(page.getByRole("button", { name: "开始定向训练" })).toBeVisible();
  await expect(page).toHaveURL(/target=target-retry/);
  await page.reload();
  await expect(page.getByRole("button", { name: "开始定向训练" })).toBeEnabled();
  await page.getByRole("button", { name: "开始定向训练" }).click();
  await expect(page).toHaveURL(/interview\/jd-retry-session/);

  expect(startRequests).toHaveLength(2);
  expect(startRequests[0]).toEqual(startRequests[1]);
  expect(startRequests[0].request_key).toBe(startRequests[1].request_key);
  expect(startRequests[0].job_target_version).toBe(7);
  expect(errors).toEqual([]);
});

test("SSE 终态和 HTTP 4xx 保留响应/事件诊断号", async ({ page }) => {
  let startStatus: number | null = null;
  const errors = await mock(page, async (route, path) => {
    if (path === "/api/interview/start-stream") {
      if (startStatus !== null) {
        await route.fulfill({
          status: startStatus,
          headers: { "x-request-id": `header-${startStatus}` },
          json: { detail: "invalid start", request_id: `body-${startStatus}` },
        });
        return true;
      }
      await route.fulfill({
        status: 200,
        headers: { "content-type": "text/event-stream", "x-request-id": "header-stream-id" },
        body: [
          { type: "error", message: "模拟 SSE 错误", request_id: "event-stream-id" },
          { type: "done", terminal: "error" },
        ].map(event => `data: ${JSON.stringify(event)}\n\n`).join(""),
      });
      return true;
    }
    return false;
  });
  await page.goto("/training");
  await page.getByRole("button", { name: "选择领域 Agent 工程" }).click();
  await page.getByRole("button", { name: "开始面试", exact: true }).click();
  await expect(page.getByText(/诊断号 event-stream-id/)).toBeVisible();
  expect(errors).toEqual([]);

  startStatus = 422;
  await page.getByRole("button", { name: "开始面试", exact: true }).click();
  await expect(page.getByText(/诊断号 body-422/)).toBeVisible();
  expect(await page.evaluate(() => sessionStorage.getItem("training:start-request:v1:contract-user"))).toBeNull();
});

test("复盘用 question_id 配答案；仅旧记录唯一题干精确匹配且标注推断", async ({ page }) => {
  const q1 = { id: "q1", question: "解释 Promise" };
  const q2 = { id: "q2", question: "解释 Promise 并发控制" };
  const q3 = { id: "q3", question: "说明旧记录兼容方式" };
  await mock(page, async (route, path) => {
    if (path !== "/api/interview/review/review-id") return false;
    await json(route, {
      mode: "topic_drill", topic: "agent", topic_name: "Agent 工程",
      review: "复盘报告", questions: [q1, q2, q3],
      scores: [q1, q2, q3].map((q, index) => ({ question_id: q.id, score: 6 + index, assessment: "已核对" })),
      transcript: [
        { role: "assistant", content: q2.question, question_id: "q2" },
        { role: "user", content: "ID q2 answer", question_id: "q2" },
        { role: "assistant", content: q1.question, question_id: "q1" },
        { role: "user", content: "ID q1 answer", question_id: "q1" },
        { role: "assistant", content: q3.question },
        { role: "user", content: "Legacy exact answer" },
      ],
    });
    return true;
  });
  await page.goto("/review/review-id");
  await expect(page.getByText("ID q1 answer", { exact: true })).toBeVisible();
  await expect(page.getByText("ID q2 answer", { exact: true })).toBeVisible();
  await expect(page.getByText("Legacy exact answer", { exact: true })).toBeVisible();
  await expect(page.getByText("旧记录：按题干匹配")).toBeVisible();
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
    // Real pointer input has coordinates; the shared pointer FX listens to
    // this same event and must not receive undefined positions in fake time.
    window.dispatchEvent(new PointerEvent("pointerdown", { clientX: 20, clientY: 20, pointerType: "mouse" }));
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
    if (path === "/api/settings/ai/channels") { await json(route, { llm: { channels: [stored], health: [{ id: "primary", healthy: false, available: false, probing: true }], defaults: { context_window: 1000000, max_output_tokens: 128000, temperature: null } }, embedding: { channels: [], health: [] }, reranker: { channels: [], health: [] } }); return true; }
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
  await expect(page.getByTitle("正在探测恢复")).toBeVisible();
  await expect(page.getByText("Tier", { exact: true })).toHaveCount(0);
  await expect(page.getByText("默认上下文窗口（兜底）", { exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "采用 1M / 128K 能力配置" }).click();
  await page.getByText("供应商可选参数与能力", { exact: true }).click();
  const wireCap = page.getByLabel("发送给供应商的输出上限（tokens，可留空）");
  await expect(wireCap).toBeEmpty();
  await wireCap.fill("4096");
  await page.getByLabel("Reasoning effort（可留空）").fill("adaptive");
  await page.getByRole("button", { name: "Save LLM Channels" }).click();
  await expect.poll(() => submitted?.[0]?.context_window).toBe(1000000);
  expect(submitted[0].max_output_tokens).toBe(128000);
  expect(submitted[0].provider_max_tokens).toBe(4096);
  expect(submitted[0].reasoning_effort).toBe("adaptive");
  expect(submitted[0].keys).toEqual(["********"]);
  for (const key of ["tier", "timeout", "max_tokens"]) expect(submitted[0]).not.toHaveProperty(key);
  await page.reload();
  await expect(page.getByLabel("最大输出（tokens）")).toHaveValue("128000");
  await page.getByText("供应商可选参数与能力", { exact: true }).click();
  await expect(wireCap).toHaveValue("4096");
  await wireCap.fill("");
  await page.getByRole("button", { name: "Save LLM Channels" }).click();
  await expect.poll(() => submitted?.[0]?.provider_max_tokens).toBe(null);
  expect(submitted[0].max_output_tokens).toBe(128000);
  await page.getByLabel("上下文容量（tokens）").scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath("model-settings.png") });
  expect(errors).toEqual([]);
});

test("重新打开练习时合并离线草稿并同步到服务端", async ({ page }) => {
  let synced: any = null;
  await mock(page, async (route, path) => {
    if (path === "/api/interview/session/contract-session" && route.request().method() === "GET") {
      await json(route, {
        ...session,
        mode: "topic_drill",
        questions: [question],
        meta: { question_quality: quality, progress: { current_index: 0, partial_answers: { "1": "older server answer" }, hints: {} } },
      });
      return true;
    }
    if (path === "/api/interview/session/contract-session/progress") {
      synced = route.request().postDataJSON();
      await json(route, { ok: true });
      return true;
    }
    return false;
  });
  await page.goto("/");
  await page.evaluate(() => localStorage.setItem("draft:v2:contract-user:drill:draft:contract-session", JSON.stringify({
      current_index: 0,
      partial_answers: { "1": "newer offline answer" },
      hints: {},
      savedAt: Date.now(),
    })));
  expect(await page.evaluate(() => localStorage.getItem("draft:v2:contract-user:drill:draft:contract-session"))).toContain("newer offline answer");
  await page.goto("/interview/contract-session");
  await expect(page.locator("textarea").first()).toHaveValue("newer offline answer");
  await expect.poll(() => synced?.partial_answers?.["1"]).toBe("newer offline answer");
  await expect.poll(() => page.evaluate(() => localStorage.getItem("draft:v2:contract-user:drill:draft:contract-session"))).toBeNull();
});

// BrowserRouter keeps this state on a history entry across reload and Back.
async function enterSession(page: Page, id: string, state: Record<string, unknown>) {
  await page.evaluate(({ id, state }) => {
    history.pushState({ usr: state, idx: (history.state?.idx ?? 0) + 1, key: id }, "", `/interview/${id}`);
    window.dispatchEvent(new PopStateEvent("popstate"));
  }, { id, state });
}

test("练习恢复失败不启用保存、离开写入或自动评估；离线对账失败时保留草稿", async ({ page }) => {
  const writes: unknown[] = [];
  let readFails = true, evaluations = 0;
  await mock(page, async (route, path) => {
    if (path === "/api/interview/session/contract-session") {
      if (readFails) await route.fulfill({ status: 503, body: "会话读取失败" });
      else await json(route, { ...session, meta: { progress: { current_index: 0, partial_answers: { "2": "服务端答案" } } } });
      return true;
    }
    if (path.endsWith("/progress")) {
      writes.push(route.request().postDataJSON());
      await route.fulfill({ status: 503, body: "离线" }); return true;
    }
    if (path.includes("/interview/end/")) { evaluations++; await json(route, {}); return true; }
    return false;
  });
  await page.goto("/training");
  await expect(page.getByRole("button", { name: /开始面试/ })).toBeVisible();
  await page.evaluate(() => localStorage.setItem("draft:v2:contract-user:drill:draft:contract-session", JSON.stringify({ partial_answers: { "1": "离线答案" } })));
  await enterSession(page, "contract-session", { ...session, autoEvaluate: true });
  await expect(page.getByText("面试会话加载失败")).toBeVisible();
  await page.evaluate(() => window.dispatchEvent(new Event("pagehide")));
  await page.waitForTimeout(550); // beyond autosave debounce
  expect(writes).toHaveLength(0);
  readFails = false;
  await page.getByRole("button", { name: "重新加载" }).click();
  await expect(page.getByText(/未能同步离线答案/)).toBeVisible();
  await page.getByRole("button", { name: "返回首页" }).click();
  expect(writes).toEqual([{ current_index: 0, partial_answers: { "1": "离线答案", "2": "服务端答案" }, hints: {} }]);
  expect(evaluations).toBe(0);
  expect(await page.evaluate(() => localStorage.getItem("draft:v2:contract-user:drill:draft:contract-session"))).toContain("离线答案");
});

test("同路由切换会话不应用迟到的旧响应，也不把旧进度写给新会话", async ({ page }) => {
  let unblock!: () => void, started = false;
  const held = new Promise<void>(resolve => { unblock = resolve; });
  const writes: { path: string; answers: Record<string, string> }[] = [];
  await mock(page, async (route, path) => {
    if (path.startsWith("/api/interview/session/") && !path.endsWith("/progress") && route.request().method() === "GET") {
      const id = path.split("/").at(-1);
      if (id === "first") { started = true; await held; }
      await json(route, { ...session, session_id: id, meta: { progress: { partial_answers: { "1": `保存的 ${id}` } } } }); return true;
    }
    if (path.endsWith("/progress")) { writes.push({ path, answers: route.request().postDataJSON().partial_answers }); await json(route, {ok:true}); return true; }
    return false;
  });
  await page.goto("/interview/first");
  try {
    await expect.poll(() => started).toBe(true);
    await enterSession(page, "second", { mode: "topic_drill" });
    await expect(page.locator("textarea").first()).toHaveValue("保存的 second");
  } finally { unblock(); }
  await page.locator("textarea").first().fill("第二场的新答案");
  await expect.poll(() => writes.length).toBe(1);
  expect(writes[0]).toEqual({ path: "/api/interview/session/second/progress", answers: { "1": "第二场的新答案" } });
});

test("历史页自动评估只执行一次，刷新或返回不重复生成；已完成的会话不写草稿", async ({ page }) => {
  let evaluations = 0, writes = 0;
  await mock(page, async (route, path) => {
    if (path === "/api/interview/session/contract-session") {
      await json(route, { ...session, review: evaluations ? "既有报告" : "", meta: { progress: { partial_answers: { "1": "服务端答案" } } } }); return true;
    }
    if (path.endsWith("/progress")) { writes++; await json(route, {ok:true}); return true; }
    if (path.includes("/interview/end/")) {
      evaluations++; expect(route.request().postDataJSON().answers).toEqual([{ question_id: 1, answer: "服务端答案" }]);
      await json(route, { review: "既有报告", scores: [], overall: {} }); return true;
    }
    if (path.includes("/interview/review/")) { await json(route, { ...session, review: "既有报告", scores: [] }); return true; }
    return false;
  });
  await page.goto("/training");
  await expect(page.getByRole("button", { name: /开始面试/ })).toBeVisible();
  await enterSession(page, "contract-session", { autoEvaluate: true });
  await expect(page).toHaveURL(/\/review\/contract-session$/);
  await page.reload(); await page.goBack();
  await expect(page).toHaveURL(/\/training$/);
  await page.evaluate(() => localStorage.setItem("draft:v2:contract-user:drill:draft:contract-session", JSON.stringify({partial_answers: { "1": "旧的本地答案" }})));
  await enterSession(page, "contract-session", { autoEvaluate: true });
  await expect(page).toHaveURL(/\/review\/contract-session$/);
  expect(evaluations).toBe(1); expect(writes).toBe(0);
});
