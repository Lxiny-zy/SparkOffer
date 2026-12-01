import { expect, test } from "@playwright/test";

test("嵌入镜像必须由管理员逐个端点声明空间，保存后仍显示预期维度", async ({ page }) => {
  const owner = { id: "owner-test", name: "测试", email: "owner@example.invalid", is_owner: true };
  let channel = { id: "primary", name: "Primary", backend: "api", api_base: "https://example.invalid/v1", api_model: "m", keys: ["********"], enabled: true, priority: 1, expected_dimensions: null as number | null, vector_space: "" };
  await page.addInitScript(user => { localStorage.setItem("token", "test"); localStorage.setItem("user", JSON.stringify(user)); }, owner);
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    if (url.hostname !== "127.0.0.1") return route.abort();
    const path = url.pathname;
    if (!path.startsWith("/api/") && path !== "/version") return route.continue();
    let data: unknown = {};
    if (path === "/api/auth/me") data = owner;
    if (path === "/api/topics") data = [];
    if (path === "/api/settings/ai/channels") data = { embedding: { channels: [channel], health: [] } };
    if (path === "/api/settings/ai/channels/embedding" && route.request().method() === "PUT") [channel] = route.request().postDataJSON();
    if (path === "/api/settings/tuning") data = { values: { retrieval: {} }, presets: {} };
    if (path.startsWith("/api/admin/")) data = { items: [], total: 0 };
    return route.fulfill({ json: data });
  });
  await page.goto("/settings");
  const toggle = page.getByText("跨端点镜像（可选）", { exact: true });
  await toggle.click();
  await expect(page.getByLabel("向量空间标识")).toBeEmpty();
  await page.getByLabel("向量空间标识").fill("model-release-a");
  await page.getByLabel("预期向量维度").fill("768");
  await page.getByRole("button", { name: "Save EMBEDDING Channels" }).click();
  await expect.poll(() => [channel.vector_space, channel.expected_dimensions]).toEqual(["model-release-a", 768]);
  await page.reload();
  await toggle.click();
  await expect(page.getByLabel("向量空间标识")).toHaveValue("model-release-a");
  await expect(page.getByLabel("预期向量维度")).toHaveValue("768");
});
