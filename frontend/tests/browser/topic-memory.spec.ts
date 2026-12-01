import { expect, test, type Page, type Route } from "@playwright/test";

const user = { id: "memory-user", name: "Test User", email: "memory@example.invalid", is_owner: false };
const claim = "Repeated answers confuse cancellation with stopping the worker thread.";
const quote = "Cancellation stops the coroutine, but a running thread keeps executing.";

async function signIn(page: Page) {
  await page.addInitScript(value => {
    localStorage.setItem("token", "browser-token");
    localStorage.setItem("user", JSON.stringify(value));
  }, user);
}

test("topic memory shows citations and lets users dispute and restore it on mobile", async ({ page }) => {
  let reviewStatus: "candidate" | "accepted" | "disputed" = "candidate";
  const submissions: unknown[] = [];
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));

  await signIn(page);
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (url.hostname !== "127.0.0.1") return route.abort();
    if (!url.pathname.startsWith("/api/")) return route.continue();
    if (url.pathname === "/api/auth/me") return json(route, user);
    if (url.pathname === "/api/topics") return json(route, { agent: { name: "Agent 工程", icon: "Brain" } });
    if (url.pathname === "/api/learning/summary") return json(route, { completed_sessions: 0 });
    if (url.pathname === "/api/profile") {
      return json(route, {
        stats: { total_sessions: 3, total_answers: 3, score_history: [] },
        weak_points: [],
        strong_points: [],
        topic_names: { agent: "Agent 工程" },
        topic_memories: {
          agent: {
            updated_at: "2026-11-20T10:00:00Z",
            items: [{
              id: "memory-1",
              category: "recurring_gap",
              claim,
              review_status: reviewStatus,
              user_note: "",
              evidence: [
                { session_id: "session-101", question_id: 1, quote, score: 5 },
                { session_id: "session-202", question_id: 2, quote, score: 6 },
              ],
            }],
          },
        },
      });
    }
    if (url.pathname === "/api/profile/topic-memories/agent/memory-1/review") {
      const body = route.request().postDataJSON();
      submissions.push(body);
      reviewStatus = body.status;
      return json(route, { ok: true });
    }
    return json(route, []);
  });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/profile");
  const section = page.getByRole("region", { name: "跨会话记忆" });
  await expect(section.getByText(claim)).toBeVisible();
  await section.getByText("查看作答依据 · 2 条").click();
  await expect(section.getByText(quote).first()).toBeVisible();
  await expect(section.getByRole("link", { name: "打开训练" })).toHaveCount(2);

  await section.getByRole("button", { name: "标记不准确" }).click();
  await expect(section.getByText("已排除")).toBeVisible();
  await section.getByRole("button", { name: "恢复并确认" }).click();
  await expect(section.getByText("已核对")).toBeVisible();

  expect(submissions).toEqual([
    { status: "disputed", note: "", expected_claim: claim },
    { status: "accepted", note: "", expected_claim: claim },
  ]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  expect(errors).toEqual([]);
});

test("a previously disputed observation outside the training window can be restored by the user", async ({ page }) => {
  await signIn(page);
  let status = "disputed";
  let posted: unknown;
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (url.hostname !== "127.0.0.1") return route.abort();
    if (!url.pathname.startsWith("/api/")) return route.continue();
    if (url.pathname === "/api/auth/me") return json(route, user);
    if (url.pathname === "/api/profile") return json(route, { stats: { total_sessions: 1 }, topic_memories: { agent: {
      items: [], reviews: {
        archived: { status, note: "old review", anchor: { claim, category: "recurring_gap", evidence: [] } },
        legacy: { status: "disputed" }, // hash only: the UI cannot safely reconstruct the original claim
      },
    } } });
    if (url.pathname === "/api/profile/topic-memories/agent/archived/review") {
      posted = route.request().postDataJSON();
      status = "accepted";
      return json(route, { ok: true });
    }
    return json(route, []);
  });
  await page.goto("/profile");
  await page.getByText("不在最近训练中的已排除观察 · 1 条").click();
  await expect(page.getByText(claim)).toBeVisible();
  await page.getByRole("button", { name: "恢复并确认" }).click();
  await expect(page.getByText(claim)).toHaveCount(0);
  expect(posted).toEqual({ status: "accepted", note: "old review", expected_claim: claim });
});

async function json(route: Route, value: unknown) {
  await route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify(value),
  });
}
