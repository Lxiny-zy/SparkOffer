import { expect, test, type Route } from "@playwright/test";

const user = { id: "md-user", name: "公式用户", email: "md@example.invalid", is_owner: false };
const json = (route: Route, value: unknown) =>
  route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(value) });

const RICH_DOC = `# 视觉几何与光学传递函数

行内公式 $SO(3)$ 与左扰动雅可比 $J_l(\\boldsymbol{\\phi})$，以及兼容写法 \\(E = [\\mathbf{t}]_\\times R\\)。

$$
\\begin{aligned}
\\frac{\\partial \\mathbf{e}}{\\partial \\delta\\boldsymbol{\\xi}} &= -\\begin{bmatrix} \\frac{f_x}{Z'} & 0 & -\\frac{f_x X'}{{Z'}^2} \\\\[4pt] 0 & \\frac{f_y}{Z'} & -\\frac{f_y Y'}{{Z'}^2} \\end{bmatrix} \\\\[4pt]
g(x, y) &= \\\\(x + y)
\\end{aligned}
$$

\\[
f_{c,\\text{incoh}} = \\frac{2\\text{NA}}{\\lambda}
\\]

$$\\mathbf{x}_2^\\top E \\mathbf{x}_1 = 0$$

| 阶段 | 关键参数 | 说明 |
| :--- | :--- | :--- |
| 1️⃣ 标定 | 内参 $K$<br>范数 $|x|$ 与 $\\|x\\|_2$ | ✅ 重投影误差 < 0.3px<br>⚠️ 支持在线自标定 |

转义换行字面量：\\<br> 保持原样；散文货币区间 $100 and $200 不解析为公式。

\`\`\`text
3D-2D 匹配点 ──► [Phase 1] P3P + RANSAC
                        │
                        ▼
                 [Phase 2] Iterative PnP
\`\`\`

\`\`\`mermaid
flowchart LR
  A[原始图像] --> B[亚像素边缘]
  B --> C[单应配准]
\`\`\`

\`\`\`mermaid
flowchart TD
  A[未闭合节点 -->
\`\`\`

\`\`\`cpp
#include <vector>
int main() {
  std::vector<int> pts = {1, 2};
  const char* env = "$HOME/data";
  return pts.size();
}
\`\`\`

\`\`\`cmake
find_package(Eigen3 REQUIRED)
\`\`\`

恶意标签测试：<img src=x onerror="window.__xss=1"> 与行内 \`$NOT_MATH$\`。

## 🎯 矢量语义图标契约

状态综述：✅ 通过、❌ 阻断、⚠️ 告警、💡 提示、🎯 核心、🐟 陪练、🔴 重点、1️⃣ 首步；行内代码 \`✅\` 保持原样。
`;

test("Markdown 全链路支持 KaTeX 公式、表格换行、ASCII 图表、Mermaid 与安全边界", async ({ page }) => {
  const externalRequests: string[] = [];
  const pageErrors: string[] = [];
  page.on("request", (req) => {
    const url = new URL(req.url());
    if (url.hostname !== "127.0.0.1") externalRequests.push(req.url());
  });
  page.on("pageerror", (err) => pageErrors.push(err.message));

  await page.addInitScript((u) => {
    localStorage.setItem("token", "md-token");
    localStorage.setItem("user", JSON.stringify(u));
  }, user);

  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.hostname !== "127.0.0.1") return route.abort();
    const p = url.pathname;
    if (p === "/version") return json(route, { git_sha: "browser-contract" });
    if (!p.startsWith("/api/")) return route.continue();
    if (p === "/api/auth/me") return json(route, user);
    if (p === "/api/topics") return json(route, { vision: { name: "视觉几何", icon: "Brain", enabled: true } });
    if (p === "/api/knowledge/overview") return json(route, { topics: {}, summary: { total_topics: 1, enabled_topics: 1, total_files: 1, total_chars: RICH_DOC.length, total_chunks: 4, total_evolutions: 0 } });
    if (p === "/api/knowledge/chunk-counts") return json(route, { counts: { vision: 4 }, total: 4 });
    if (p === "/api/knowledge/rebuild-status") return json(route, { tasks: [] });
    if (p === "/api/knowledge/vision/core") {
      return json(route, [{ filename: "geom-04.md", content: RICH_DOC, content_loaded: true, version: "v1" }]);
    }
    if (p === "/api/knowledge/vision/high_freq") return json(route, { content: "", version: "hf1" });
    if (p === "/api/knowledge/vision/stats") return json(route, { topic: "vision", file_count: 1, total_chars: RICH_DOC.length, chunk_count: 4, evolution_count: 0 });
    if (p === "/api/assistant/welcome") return json(route, { message: null });
    if (p === "/api/assistant/history") return json(route, { messages: [] });
    return json(route, []);
  });

  await page.goto("/knowledge?topic=vision");
  await page.getByRole("button", { name: "预览排版" }).click();

  const preview = page.locator(".md-content");
  await expect(preview.locator(".katex .katex-html").first()).toBeVisible();
  await expect(preview.locator(".katex-display")).toHaveCount(3);
  await expect(preview.locator(".katex-error")).toHaveCount(0);
  await expect(preview.locator("p").first()).not.toContainText("$SO(3)$");
  await expect(preview.locator("p").first()).not.toContainText("\\(");

  // Table $|x|$ + <br> rendered inside a single table row without splitting cells
  const tableRow = preview.locator("tbody tr");
  await expect(tableRow).toHaveCount(1);
  await expect(tableRow.locator("td")).toHaveCount(3);
  await expect(tableRow.locator("td").nth(1).locator(".katex")).toHaveCount(3);
  await expect(tableRow.locator("td").nth(1).locator("br")).toHaveCount(1);
  await expect(tableRow.locator("td").nth(2).locator("br")).toHaveCount(1);
  expect(await page.evaluate(() => (window as { __xss?: number }).__xss)).toBeUndefined();

  // Escaped \<br> and prose currency pairs stay literal text
  const literalPara = preview.locator("p", { hasText: "转义换行字面量：" });
  await expect(literalPara).toContainText("<br> 保持原样");
  await expect(literalPara.locator("br")).toHaveCount(0);
  await expect(literalPara).toContainText("$100 and $200");
  await expect(literalPara.locator(".katex")).toHaveCount(0);

  // Inline code $NOT_MATH$ and fenced cpp $HOME are preserved verbatim
  await expect(preview.locator("code", { hasText: "$NOT_MATH$" })).toBeVisible();
  await expect(preview.locator(".md-code-wrapper", { hasText: "cpp" })).toContainText("$HOME/data");
  await expect(preview.locator(".md-code-wrapper .md-code-lang", { hasText: "cmake" })).toBeVisible();

  // ASCII diagram, valid Mermaid diagram, and invalid Mermaid fallback without body DOM leaks
  await expect(preview.locator(".md-diagram-wrapper")).toContainText("[Phase 1] P3P + RANSAC");
  await expect(preview.locator(".md-mermaid-body svg")).toBeVisible();
  await expect(preview.getByText(/Mermaid 渲染失败，已回退源码/)).toBeVisible();
  await expect(preview.locator(".md-mermaid-wrapper", { hasText: "A[未闭合节点 -->" })).toBeVisible();
  expect(await page.evaluate(() => document.body.querySelectorAll('[id^="dmermaid"]').length)).toBe(0);

  // Vector emoji conversion in headings, table cells, and prose while preserving inline code literal
  expect(await preview.locator("svg.sig-vector-emoji").count()).toBeGreaterThanOrEqual(8);
  await expect(preview.locator('svg.sig-vector-emoji[data-vector-emoji="check-circle"]').first()).toBeVisible();
  await expect(preview.locator('svg.sig-vector-emoji[data-vector-emoji="x-circle"]').first()).toBeVisible();
  await expect(preview.locator('svg.sig-vector-emoji[data-vector-emoji="warning"]').first()).toBeVisible();
  await expect(preview.locator('svg.sig-vector-emoji[data-vector-emoji="keycap-1"]').first()).toBeVisible();
  await expect(preview.locator('svg.sig-vector-emoji[data-vector-emoji="dot-red"]').first()).toBeVisible();
  await expect(
    preview.locator("h2", { hasText: "矢量语义图标契约" }).locator('svg.sig-vector-emoji[data-vector-emoji="target"]'),
  ).toHaveCount(1);
  await expect(tableRow.locator("td").nth(0).locator('svg.sig-vector-emoji[data-vector-emoji="keycap-1"]')).toHaveCount(1);
  await expect(tableRow.locator("td").nth(2).locator('svg.sig-vector-emoji[data-vector-emoji="check-circle"]')).toHaveCount(1);
  await expect(tableRow.locator("td").nth(2).locator('svg.sig-vector-emoji[data-vector-emoji="warning"]')).toHaveCount(1);

  const inlineEmojiCode = preview.locator("code", { hasText: "✅" });
  await expect(inlineEmojiCode).toBeVisible();
  await expect(inlineEmojiCode.locator("svg.sig-vector-emoji")).toHaveCount(0);

  const visibleProseOutsideCode = await preview.evaluate((root) => {
    const clone = root.cloneNode(true) as HTMLElement;
    clone.querySelectorAll("code, pre").forEach((el) => el.remove());
    return clone.textContent ?? "";
  });
  for (const rawGlyph of ["✅", "❌", "⚠️", "⚠", "💡", "🎯", "🐟", "🔴", "1️⃣", "\u20E3"]) {
    expect(visibleProseOutsideCode).not.toContain(rawGlyph);
  }

  // Unclosed multi-line $$ block at EOF (simulating mid-stream SSE) does not flash ParseError
  await page.getByRole("button", { name: "编辑源码" }).click();
  await page.locator("textarea").fill("流式推导中：\n\n$$\n\\begin{bmatrix} 1 & 2");
  await page.getByRole("button", { name: "预览排版" }).click();
  await expect(preview).toContainText("流式推导中：");
  await expect(preview.locator(".katex-error")).toHaveCount(0);

  expect(externalRequests).toEqual([]);
  expect(pageErrors).toEqual([]);
});
