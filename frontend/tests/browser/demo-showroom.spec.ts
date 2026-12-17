import { expect, test } from "@playwright/test";

test("public Landing and /demo/* self-routing showroom render, deep-link across rooms, and interact with zero API calls", async ({
  page,
}) => {
  const apiRequests: string[] = [];
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];

  page.on("request", (req) => {
    const url = new URL(req.url());
    if (url.pathname.startsWith("/api/")) {
      apiRequests.push(`${req.method()} ${url.pathname}`);
    }
  });
  page.on("pageerror", (err) => {
    pageErrors.push(err.message);
  });
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      consoleErrors.push(msg.text());
    }
  });

  // 1. Unauthenticated Landing page (/)
  await page.goto("/");
  await expect(page.getByRole("heading", { name: /越练越懂你的/ })).toBeVisible();
  await expect(page.getByText("LIVE SNAPSHOT // 脱敏示例快照 · 零后端调用")).toBeVisible();

  const primaryHeroDemoBtn = page.getByRole("button", { name: /免登录进入 Demo 展厅/ }).first();
  await expect(primaryHeroDemoBtn).toBeVisible();

  // Landing inline sandbox tabs & deep-link affordance
  await expect(
    page.getByRole("button", { name: /去 05 展台看教练改写轨迹/ }).first(),
  ).toBeVisible();

  await page.getByRole("tab", { name: /02\s*Claim 压力追问/ }).click();
  await page.getByRole("button", { name: /模拟触发：2 轮止损切换/ }).click();
  await expect(page.getByText("STOP-LOSS TRIGGERED")).toBeVisible();

  await page.getByRole("tab", { name: /03\s*回放与证据质疑/ }).click();
  await page.getByRole("button", { name: "质疑此观察" }).click();
  await expect(page.getByText("已争议 · 不再参与推荐与 SM-2 调度")).toBeVisible();

  // Verify shared useTheme sync across Landing -> /demo
  await expect(page.locator("html")).toHaveClass(/\bdark\b/);
  await page.getByRole("button", { name: "toggle theme" }).click();
  await expect(page.locator("html")).not.toHaveClass(/\bdark\b/);

  // Jump from Landing primary CTA to /demo showroom
  await primaryHeroDemoBtn.click();
  await expect(page).toHaveURL(/\/demo$/);
  await expect(page.locator("html")).not.toHaveClass(/\bdark\b/);

  // Toggle back to dark theme inside /demo
  await page.getByRole("button", { name: "切换亮暗主题" }).click();
  await expect(page.locator("html")).toHaveClass(/\bdark\b/);

  // 2. /demo Overview renders role-based 90-second tours and all 6 rooms
  await expect(
    page.getByRole("heading", { name: /无需账号，直接实操体验核心闭环/ }),
  ).toBeVisible();
  for (const tourLabel of [
    /AI Agent 岗速览路线/,
    /后端架构岗速览路线/,
    /全栈工程岗速览路线/,
  ]) {
    await expect(page.getByRole("button", { name: tourLabel })).toBeVisible();
  }
  for (const label of [
    "岗位特训 & 准备回放",
    "实战面试 & Claim 追问",
    "知识卡片 & 共享种子",
    "长期画像 & 证据质疑",
    "教练助手 & 7 Skills",
    "2C2G 运维 & RAG 评测",
  ]) {
    await expect(page.getByText(label).first()).toBeVisible();
  }

  // 3. Room 01: /demo/job-prep (8 questions contract + codebase proof footer + cross-room deep link)
  await page.getByRole("button", { name: /从 01 号展台开始巡览/ }).click();
  await expect(page).toHaveURL(/\/demo\/job-prep$/);
  await expect(
    page.getByRole("heading", {
      name: /岗位特训营：硬性门槛置顶、三层缺口拆解与持久准备回放/,
    }),
  ).toBeVisible();
  await expect(page.getByRole("button", { name: /^Q08\s/ })).toBeVisible();
  await expect(page.getByRole("button", { name: /^Q09\s/ })).toHaveCount(0);

  const contractBar = page.getByRole("region", { name: "后端源码与自动化契约核验锚点" });
  await expect(contractBar).toBeVisible();
  await expect(contractBar.getByText("backend/graphs/job_prep.py")).toBeVisible();
  await expect(contractBar.getByText("tests/test_job_prep_chain.py")).toBeVisible();

  await page.getByRole("button", { name: /Python 检索与数据基础设施工程师/ }).click();
  await expect(page.getByText("建议投递").first()).toBeVisible();

  // Cross-room closed-loop deep link: /demo/job-prep expression gap -> /demo/assistant?skill=resume-evidence-audit
  await page.getByRole("button", { name: /去 05 展台看教练改写轨迹/ }).first().click();
  await expect(page).toHaveURL(/\/demo\/assistant\?skill=resume-evidence-audit$/);
  await expect(
    page.getByRole("heading", {
      name: /悬浮教练助手：单 Agent \+ 19 工具 \+ 7 套渐进披露技能与 ToolPolicy 围栏/,
    }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: /证据链审计：检出 2 处空泛形容词/ }),
  ).toBeVisible();
  await expect(contractBar.getByText("backend/assistant_policy.py")).toBeVisible();

  // Verify Round-3 skip note and scenario switch reset
  await page.getByRole("button", { name: /模拟跳过细则（省预算）/ }).click();
  await expect(
    page.getByText("已跳过细则文件，仅基于 SKILL.md 核心框架输出精简结论"),
  ).toBeVisible();

  await page.getByRole("button", { name: /ToolPolicy 对称围栏拦截实录/ }).first().click();
  await expect(page.getByText(/WAITING_FOR_USER|DUPLICATE_NAVIGATION/).first()).toBeVisible();

  // 4. Room 02: /demo/interview (via sidebar navigation)
  await page
    .getByLabel("Demo 展厅导航")
    .getByRole("button", { name: /实战面试 & Claim 追问/ })
    .click();
  await expect(page).toHaveURL(/\/demo\/interview$/);
  await expect(
    page.getByRole("heading", {
      name: /实战模拟场：LangGraph 状态机与 5 类简历 Claim 压力追问/,
    }),
  ).toBeVisible();
  await expect(contractBar.getByText("backend/graphs/resume_interview.py")).toBeVisible();
  const evalToggle = page.getByRole("button", { name: /面试官内部 EVAL/ }).first();
  await expect(evalToggle).toBeVisible();
  await evalToggle.click();

  // 5. Room 03: /demo/knowledge
  await page
    .getByLabel("Demo 展厅导航")
    .getByRole("button", { name: /知识卡片 & 共享种子/ })
    .click();
  await expect(page).toHaveURL(/\/demo\/knowledge$/);
  await expect(
    page.getByRole("heading", {
      name: /知识训练场：简历锚点聚合出卡、SM-2 翻卡强化与 Shared-Seed 知识库/,
    }),
  ).toBeVisible();
  await expect(page.getByText(/自动 unlink 删除 rag_vector\.json/)).toBeVisible();
  await page.getByRole("button", { name: /软隐藏内置文档/ }).first().click();
  await expect(page.locator("pre", { hasText: '"legacy_chunking_v1.md"' })).toBeVisible();
  await page.getByRole("button", { name: /模拟「AI 补写」/ }).first().click();
  await expect(page.getByText(/ai_supplement/).first()).toBeVisible();

  // 6. Room 04: /demo/profile
  await page
    .getByLabel("Demo 展厅导航")
    .getByRole("button", { name: /长期画像 & 证据质疑/ })
    .click();
  await expect(page).toHaveURL(/\/demo\/profile$/);
  await expect(
    page.getByRole("heading", {
      name: /成长报告：Mem0 风格长期画像、确定性掌握度与可质疑学习证据/,
    }),
  ).toBeVisible();
  await expect(page.getByText(/memory\.py:1478/)).toBeVisible();
  await page.getByRole("button", { name: "标记这条判断不准确" }).first().click();
  await expect(page.getByRole("button", { name: "恢复此项训练建议" }).first()).toBeVisible();

  // 7. Room 06: /demo/diagnostics?tab=rag (direct deep-link reload + tab switch)
  await page.goto("/demo/diagnostics?tab=rag");
  await expect(
    page.getByRole("heading", {
      name: /生产底座：2C2G 零外部监控栈诊断面板、阴性对照探针与双轨 RAG 评测/,
    }),
  ).toBeVisible();
  await expect(page.getByText(/90\.4%/).first()).toBeVisible();
  await expect(contractBar.getByText("tests/test_rag_baseline_guard.py")).toBeVisible();

  await page.getByRole("tab", { name: /01 · 运维诊断面板/ }).click();
  await expect(page.getByText("8 / 20 核心分区摘录")).toBeVisible();

  expect(apiRequests).toEqual([]);
  expect(pageErrors).toEqual([]);
  expect(consoleErrors).toEqual([]);
});
