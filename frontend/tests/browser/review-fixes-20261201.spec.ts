import { expect, test, type Page } from "@playwright/test";

const owner = { id: "owner-test", name: "测试", email: "owner@example.invalid", is_owner: true };

async function signIn(page: Page) {
  await page.addInitScript(user => {
    localStorage.setItem("token", "test");
    localStorage.setItem("user", JSON.stringify(user));
  }, owner);
}

test("删除中间一把 API key 时，保存的是剩余两把的槽位", async ({ page }) => {
  await signIn(page);
  const channel = {
    id: "primary", name: "Primary", backend: "api", api_base: "https://example.invalid/v1", api_model: "m",
    keys: ["********#0", "********#1", "********#2"], enabled: true, priority: 1,
    expected_dimensions: null, vector_space: "",
  };
  let saved: { keys: string[] } | null = null;
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (url.hostname !== "127.0.0.1") return route.abort();
    const path = url.pathname;
    if (!path.startsWith("/api/") && path !== "/version") return route.continue();
    let data: unknown = {};
    if (path === "/api/auth/me") data = owner;
    if (path === "/api/topics") data = [];
    if (path === "/api/settings/ai/channels") data = { embedding: { channels: [channel], health: [] } };
    if (path === "/api/settings/ai/channels/embedding" && route.request().method() === "PUT") [saved] = route.request().postDataJSON();
    if (path === "/api/settings/tuning") data = { values: { retrieval: {} }, presets: {} };
    if (path.startsWith("/api/admin/")) data = { items: [], total: 0 };
    return route.fulfill({ json: data });
  });
  await page.goto("/settings");
  await page.getByRole("button", { name: "Remove API key 2" }).first().click();
  await page.getByRole("button", { name: "Save EMBEDDING Channels" }).click();
  await expect.poll(() => saved?.keys).toEqual(["********#0", "********#2"]);
});

test("问答重新生成失败时恢复显示原回答", async ({ page }) => {
  await signIn(page);
  const session = { id: "qa-1", title: "会话", created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z" };
  const messages = [
    { role: "user", content: "什么是乐观锁？", created_at: "2026-12-01T00:00:00Z", images: [] },
    { role: "assistant", content: "原来的完整回答", created_at: "2026-12-01T00:00:01Z", images: [] },
  ];
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (url.hostname !== "127.0.0.1") return route.abort();
    const path = url.pathname;
    if (!path.startsWith("/api/") && path !== "/version") return route.continue();
    if (path === "/api/qa-arena/sessions/qa-1/regenerate") {
      const frames = [
        { type: "stage", stage: "answering", message: "正在作答…" },
        { type: "token", content: "半截新" },
        { type: "error", message: "重新生成被中断（原回答已保留）" },
      ];
      return route.fulfill({
        status: 200,
        headers: { "content-type": "text/event-stream" },
        body: frames.map(f => `data: ${JSON.stringify(f)}\n\n`).join(""),
      });
    }
    let data: unknown = {};
    if (path === "/api/auth/me") data = owner;
    if (path === "/api/topics") data = [];
    if (path === "/api/qa-arena/sessions") data = { sessions: [session], total: 1 };
    if (path === "/api/qa-arena/sessions/qa-1/messages") data = { messages };
    return route.fulfill({ json: data });
  });
  await page.goto("/qa-arena");
  await expect(page.getByText("原来的完整回答")).toBeVisible();
  await page.getByRole("button", { name: "重新生成" }).click();
  await expect(page.getByText("重新生成被中断（原回答已保留）")).toBeVisible();
  await expect(page.getByText("原来的完整回答")).toBeVisible();
  await expect(page.getByText("半截新")).toHaveCount(0);
});

test("历史图片因单次预算省略时在回答结束后仍保留可见提示", async ({ page }) => {
  await signIn(page);
  const session = { id: "qa-1", title: "会话", created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z" };
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (url.hostname !== "127.0.0.1") return route.abort();
    const path = url.pathname;
    if (!path.startsWith("/api/") && path !== "/version") return route.continue();
    if (path === "/api/qa-arena/sessions/qa-1/chat") {
      const frames = [
        { type: "stage", stage: "memory", message: "正在检索相关记忆…；本次模型请求图片上限 24 MiB，历史图片 5 张因预算未发送；会话记录未被删除" },
        { type: "stage", stage: "thinking", message: "正在思考…" },
        { type: "stage", stage: "answering", message: "正在作答…" },
        { type: "token", content: "测试回答" },
        { type: "done", terminal: "success" },
      ];
      return route.fulfill({
        status: 200,
        headers: { "content-type": "text/event-stream" },
        body: frames.map(frame => `data: ${JSON.stringify(frame)}\n\n`).join(""),
      });
    }
    let data: unknown = {};
    if (path === "/api/auth/me") data = owner;
    if (path === "/api/topics") data = [];
    if (path === "/api/qa-arena/sessions") data = { sessions: [session], total: 1 };
    if (path === "/api/qa-arena/sessions/qa-1/messages") data = { messages: [] };
    return route.fulfill({ json: data });
  });
  await page.goto("/qa-arena");
  await page.getByRole("textbox", { name: "输入问题" }).fill("继续刚才的话题");
  await page.getByRole("button", { name: "发送问题" }).click();
  const notice = page.getByRole("status").filter({ hasText: "5 张因预算未发送" });
  await expect(notice).toContainText("会话记录未被删除");
  await expect(page.getByText("测试回答")).toBeVisible();
  await expect(notice).toBeVisible();
});
