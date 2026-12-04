import { expect, test, type Route } from "@playwright/test";

const owner = { id: "owner-test", name: "测试", email: "owner@example.invalid", is_owner: true };
const json = (route: Route, value: unknown) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(value) });

test("字体不请求 Google Fonts，助手代码块仍可语法高亮", async ({ page }) => {
  const externalFontRequests: string[] = [];
  const pageErrors: string[] = [];
  page.on("request", request => {
    if (/^https:\/\/(fonts\.googleapis\.com|fonts\.gstatic\.com)\//.test(request.url())) {
      externalFontRequests.push(request.url());
    }
  });
  page.on("pageerror", error => pageErrors.push(error.message));
  await page.addInitScript(user => {
    localStorage.setItem("token", "test");
    localStorage.setItem("user", JSON.stringify(user));
  }, owner);
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (url.hostname !== "127.0.0.1") return route.abort();
    const path = url.pathname;
    if (path === "/version") return json(route, { git_sha: "browser-contract" });
    if (!path.startsWith("/api/")) return route.continue();
    if (path === "/api/auth/me") return json(route, owner);
    if (path === "/api/topics") return json(route, []);
    if (path === "/api/profile") return json(route, { weak_points: [], topic_mastery: {}, stats: {} });
    if (path === "/api/resume/status") return json(route, { has_resume: false });
    if (path === "/api/assistant/welcome") return json(route, { message: null });
    if (path === "/api/assistant/history") return json(route, { messages: [] });
    if (path === "/api/assistant/chat") {
      const content = '```typescript\nconst greeting: string = "hello";\n```';
      const events = [
        { type: "token", content },
        { type: "done", terminal: "success", status: "completed" },
      ];
      return route.fulfill({
        status: 200,
        contentType: "text/event-stream",
        body: events.map(event => `data: ${JSON.stringify(event)}\n\n`).join(""),
      });
    }
    return json(route, []);
  });

  await page.goto("/training");
  const bodyFontFamily = await page.locator("body").evaluate(element => getComputedStyle(element).fontFamily);
  expect(bodyFontFamily).toContain("system-ui");
  expect(bodyFontFamily).toContain("sans-serif");

  await page.locator('button[title^="拖动我"],button[aria-label="Open assistant"]').click();
  await page.getByRole("textbox", { name: "Assistant message" }).fill("给我一段 TypeScript 示例");
  await page.getByRole("button", { name: "Send message" }).click();

  const codeBlock = page.locator(".md-code-wrapper");
  await expect(codeBlock.locator(".md-code-lang")).toHaveText("typescript");
  await expect(codeBlock.locator("pre")).toContainText('const greeting: string = "hello";');
  await expect(codeBlock.locator("pre span").first()).toBeVisible();
  expect(externalFontRequests).toEqual([]);
  expect(pageErrors).toEqual([]);
});
