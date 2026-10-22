// Run with playwright-cli run-code --filename=../tests/browser/assistant_smoke.js
// against `npm run preview -- --host 127.0.0.1 --port 4179` from frontend/.
// All API traffic is intercepted: no real user data or model calls.
async page => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
  page.removeAllListeners("pageerror");
  const errors = [];
  const receipts = [];
  let scenario = "failed";
  const user = { id: "ui-test", name: "UI Test", email: "test@example.invalid" };
  page.on("pageerror", error => errors.push(String(error)));
  await page.context().addInitScript(({ user }) => {
    localStorage.setItem("token", "ui-test-token");
    localStorage.setItem("user", JSON.stringify(user));
  }, { user });
  await page.route("**/api/**", async route => {
    const path = "/api" + route.request().url().split("/api")[1].split("?")[0];
    const json = value => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(value) });
    if (path === "/api/auth/me") return json(user);
    if (path === "/api/assistant/history") return json({ messages: [] });
    if (path === "/api/assistant/welcome") return json({ message: null });
    if (path === "/api/favorites/tags") return json([]);
    if (path === "/api/assistant/chat") {
      const events = scenario === "failed" ? [
        { type: "token", content: "本轮查询未成功，请稍后重试。" },
        { type: "done", terminal: "error", status: "failed" },
      ] : [
        { type: "action", action: "start_interview", action_id: "action-test", mode: "topic_drill", topic: "python" },
        { type: "token", content: "正在为你准备训练。" },
        { type: "done", terminal: "success", status: "awaiting_action" },
      ];
      return route.fulfill({ status: 200, contentType: "text/event-stream", body: events.map(e => "data: " + JSON.stringify(e) + "\n\n").join("") });
    }
    if (path === "/api/interview/start") return json({
      session_id: "session-test", mode: "topic_drill", topic: "python",
      questions: [{ id: 1, question: "解释 Python GIL", difficulty: 3, category: "concept" }],
    });
    if (path === "/api/assistant/actions/action-test/result") {
      receipts.push(route.request().postDataJSON());
      return json({ status: "succeeded" });
    }
    if (path === "/api/topics") return json({ python: { name: "Python", icon: "Code" } });
    return json({ items: [], total: 0, messages: [], topics: [] });
  });
  await page.goto("http://127.0.0.1:4179/favorites");
  const open = () => page.locator('button[title^="拖动我"],button[aria-label="Open assistant"]').click();
  await open();
  await page.getByRole("textbox", { name: "Assistant message" }).fill("查询我的画像");
  await page.getByRole("textbox", { name: "Assistant message" }).press("Enter");
  await page.getByText("本轮查询未成功，请稍后重试。", { exact: true }).first().waitFor();
  await page.getByRole("button", { name: "Send message" }).waitFor();
  await page.screenshot({ path: ".tmp-ui-check/assistant-failed.png" });
  if (await page.getByText("操作完成。", { exact: true }).count()) throw new Error("Failure rendered as success");
  scenario = "success";
  await page.getByRole("textbox", { name: "Assistant message" }).fill("开始 Python 训练");
  await page.getByRole("textbox", { name: "Assistant message" }).press("Enter");
  await page.waitForURL("**/interview/session-test");
  await page.getByText("解释 Python GIL", { exact: true }).waitFor();
  await page.screenshot({ path: ".tmp-ui-check/assistant-created.png" });
  if (receipts.length !== 1 || !receipts[0].succeeded || receipts[0].session_id !== "session-test") {
    throw new Error("Missing verified-session receipt: " + JSON.stringify(receipts));
  }
  if (errors.length) throw new Error("Page errors: " + errors.join("\n"));
  return { failed_result_visible: true, navigated_to_created_session: true, receipts, page_errors: errors };
}
