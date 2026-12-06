import { expect, test, type Page, type Route } from "@playwright/test";

type ApiHandler = (path: string, route: Route, method: string) => Promise<boolean> | boolean;

const mockUser = {
  id: "contract-user",
  name: "测试用户",
  email: "contract@example.invalid",
  is_owner: false,
};

const json = (route: Route, value: unknown) =>
  route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(value) });

async function mockApi(page: Page, handler: ApiHandler) {
  await page.addInitScript((u) => {
    localStorage.setItem("token", "test-token");
    localStorage.setItem("user", JSON.stringify(u));
    localStorage.removeItem("knowledge-training:source");
    localStorage.removeItem("knowledge-training:session:__resume__");
  }, mockUser);

  await page.context().route("**/*", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.hostname !== "127.0.0.1") {
      await route.abort();
      return;
    }
    if (url.pathname === "/version") {
      await json(route, { git_sha: "browser-contract" });
      return;
    }
    if (!url.pathname.startsWith("/api/")) {
      await route.continue();
      return;
    }
    const path = `${url.pathname}${url.search}`;
    if (await handler(path, route, req.method())) return;
    if (url.pathname === "/api/auth/me") return json(route, mockUser);
    if (url.pathname === "/api/knowledge/rebuild-status") return json(route, { active: false, tasks: [] });
    if (url.pathname === "/api/assistant/welcome") return json(route, { message: null });
    if (url.pathname === "/api/assistant/history") return json(route, { messages: [] });
    if (url.pathname === "/api/training-runs") return json(route, { items: [] });
    return json(route, {});
  });

  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  return errors;
}

test("Knowledge card session state, ordered-list & display KaTeX, stage filter, checkbox shortcuts, and weak retry", async ({ page }) => {
  const futureDate = "2099-01-10T00:00:00Z";
  const savedCards = [
    {
      id: "card-1",
      topic: "vision_cpp",
      title: "透视投影与齐次除法",
      question: "为什么透视投影矩阵需要齐次坐标除法？",
      answer:
        "1. **结论**：齐次坐标将非线性透视缩放表示为线性矩阵乘法，最终通过 $x' = X/Z$ 完成透视除法。\n2. **机制**：投影矩阵把深度写入 $w = -z$ 通道，光栅化前统一除以 $w$。\n3. **易错点**：切勿在 $Z \\to 0$ 时直接归一化，需先做近裁剪面剔除。",
      knowledge:
        "投影几何由以下矩阵方程给出：\n$$\ns \\begin{bmatrix} u \\\\ v \\\\ 1 \\end{bmatrix} = K [R \\mid t] P_{3D}\n$$",
      example: "例如相机内参 $f_x = 800$ 时，点 $(1, 0, 2)$ 映射偏移为 $400$ 像素。",
      mnemonic: "先升维做线性变换，再除 w 回二维。",
      tags: ["视觉几何", "Eigen"],
      depth: "understand",
      familiarity: "uncertain",
      review_count: 1,
      next_review: "2020-01-01T00:00:00Z",
      sr_state: { interval_days: 1, ease_factor: 2.5, repetitions: 1, next_review: "2020-01-01T00:00:00Z" },
      source_refs: [
        { filename: "01_geometry.md", header_path: "透视投影" },
        { filename: "02_camera.md", header_path: "内参标定" },
      ],
    },
    {
      id: "card-2",
      topic: "vision_cpp",
      title: "Eigen 固定与动态矩阵分配",
      question: "Eigen::MatrixXd 与固定尺寸矩阵的分配差异？",
      answer: "**结论**：固定尺寸矩阵在栈上分配，动态矩阵在堆上分配。",
      knowledge: "小于 4x4 优先用 `Eigen::Matrix3d` 或 `Matrix4f`。",
      example: "如旋转矩阵使用 `Eigen::Matrix3d` 避免堆分配。",
      mnemonic: "小固定栈，大动态堆。",
      tags: ["Eigen"],
      depth: "basic",
      familiarity: "known",
      review_count: 1,
      next_review: futureDate,
      sr_state: { interval_days: 3, ease_factor: 2.5, repetitions: 2, next_review: futureDate },
      source_refs: [{ filename: "03_eigen.md", header_path: "矩阵内存" }],
    },
  ];

  const errors = await mockApi(page, async (path, route, method) => {
    if (path === "/api/knowledge-training/availability") {
      await json(route, {
        topics: {
          vision_cpp: {
            name: "Vision C++",
            icon: "Cpu",
            enabled: true,
            file_count: 2,
            chunk_count: 8,
            available: true,
            due_count: 1,
            saved_count: 2,
          },
        },
      });
      return true;
    }
    if (path.startsWith("/api/knowledge-training/cards/saved")) {
      await json(route, { items: savedCards, total: savedCards.length });
      return true;
    }
    if (path === "/api/knowledge-training/review" && method === "POST") {
      const payload = route.request().postDataJSON() as { card_id: string; familiarity: string };
      const card = savedCards.find((c) => c.id === payload.card_id)!;
      await json(route, {
        ok: true,
        card: {
          ...card,
          familiarity: payload.familiarity,
          review_count: (card.review_count || 0) + 1,
          next_review: futureDate,
          sr_state: { interval_days: 6, ease_factor: 2.6, repetitions: 2, next_review: futureDate },
        },
      });
      return true;
    }
    return false;
  });

  await page.goto("/knowledge-training?source=scatter");
  await page.getByRole("button", { name: /已保存/ }).click();

  // Even when server cards already carry familiarity, session progress starts at 0/2 with completion banner hidden
  await expect(page.getByText("为什么透视投影矩阵需要齐次坐标除法？")).toBeVisible();
  await expect(page.getByText("本轮卡片已全部标记")).toHaveCount(0);
  await expect(page.locator("aside.sig-workspace-rail")).toContainText("0/2");

  // savedFilter synchronizes the main stage card as well as the empty-filter state
  const filterGroup = page.getByRole("group", { name: "熟悉度筛选" });
  await filterGroup.getByRole("button", { name: "已掌握" }).click();
  await expect(page.getByRole("heading", { name: "Eigen 固定与动态矩阵分配" })).toBeVisible();
  await expect(page.getByText("01 / 01")).toBeVisible();
  await filterGroup.getByRole("button", { name: "不会" }).click();
  await expect(page.getByRole("heading", { name: "当前筛选条件下暂无卡片" })).toBeVisible();
  await page.getByRole("button", { name: "显示全部卡片" }).click();
  await expect(page.getByRole("heading", { name: "透视投影与齐次除法" })).toBeVisible();
  await expect(page.getByText("01 / 02")).toBeVisible();

  await expect(page.getByText("// RECALL CHECK")).toBeVisible();
  await expect(page.getByText("核心知识", { exact: true })).toHaveCount(0);

  // Ordered-list 3-layer answer parses cleanly without dangling "2." / "3." markers
  await page.getByRole("button", { name: "查看答案" }).click();
  const answerSection = page.locator("section", { hasText: "参考答案" }).last();
  await expect(page.getByText("01 结论")).toBeVisible();
  await expect(page.getByText("02 机制")).toBeVisible();
  await expect(page.getByText("03 易错点")).toBeVisible();
  await expect(answerSection).not.toContainText("2.");
  await expect(answerSection).not.toContainText("3.");
  await expect(page.locator(".katex").first()).toBeVisible();
  await expect(page.getByText("核心知识", { exact: true })).toHaveCount(0);

  // Multi-line $$...$$ in 核心知识 renders .katex-display instead of splitting into bullet lines
  await page.getByRole("button", { name: "展开核心知识与例子" }).click();
  await expect(page.getByText("核心知识", { exact: true })).toBeVisible();
  await expect(page.getByText("// 记忆口诀")).toBeVisible();
  await expect(page.locator(".katex-display")).toBeVisible();

  // Multi-source refs footer
  await expect(page.getByText("01_geometry.md / 透视投影")).toBeVisible();
  await expect(page.getByText("02_camera.md / 内参标定")).toBeVisible();

  // Rate card 1 as uncertain -> SM-2 response merges into card state (review_count -> 2), progress 1/2
  await page.getByRole("button", { name: /模糊 \+\d+天/ }).click();
  await expect(page.getByText("已复习 2 次")).toBeVisible();
  await expect(page.locator("aside.sig-workspace-rail")).toContainText("1/2");

  // Navigate to card 2, toggle auto-advance checkbox, and verify Space + "1" shortcuts still work with checkbox focused
  await page.keyboard.press("ArrowRight");
  await expect(page.getByText("Eigen::MatrixXd 与固定尺寸矩阵的分配差异？")).toBeVisible();
  const autoAdvanceCheckbox = page.getByRole("checkbox", { name: "标记后自动切下一张" });
  await autoAdvanceCheckbox.click();
  await expect(autoAdvanceCheckbox).toBeChecked();
  await page.keyboard.press(" ");
  await expect(page.getByText("01 结论")).toBeVisible();
  await expect(autoAdvanceCheckbox).toBeChecked();
  await page.keyboard.press("1");
  await expect(page.locator("aside.sig-workspace-rail")).toContainText("2/2");
  await expect(page.getByText("本轮卡片已全部标记")).toBeVisible();

  // Clicking "重练未掌握" narrows the deck strictly to weak cards (card-1 -> 01 / 01) and resets its session state
  await page.getByRole("button", { name: "重练未掌握" }).click();
  await expect(page.getByRole("heading", { name: "透视投影与齐次除法" })).toBeVisible();
  await expect(page.getByText("01 / 01")).toBeVisible();
  await expect(page.getByText("// RECALL CHECK")).toBeVisible();
  await expect(page.getByText("本轮卡片已全部标记")).toHaveCount(0);
  await expect(page.locator("aside.sig-workspace-rail")).toContainText("0/1");
  await page.getByRole("button", { name: "返回本轮全部卡片" }).click();
  await expect(page.getByText("01 / 02")).toBeVisible();
  expect(errors).toEqual([]);
});

test("Knowledge overview quick-edit modal, 3-way readiness status, and empty filter reset", async ({ page }) => {
  const topicsState: Record<string, { name: string; icon: string; enabled: boolean }> = {
    python: { name: "Python 核心", icon: "Terminal", enabled: true },
    rust_notes: { name: "Rust 笔记", icon: "Cpu", enabled: true },
    empty_box: { name: "待整理笔记", icon: "BookOpen", enabled: false },
  };
  let patchBody: Record<string, unknown> | null = null;

  const errors = await mockApi(page, async (path, route, method) => {
    if (path === "/api/topics") {
      await json(route, topicsState);
      return true;
    }
    if (path === "/api/topics/python" && method === "PATCH") {
      patchBody = route.request().postDataJSON() as Record<string, unknown>;
      topicsState.python = { ...topicsState.python, name: String(patchBody.name), icon: String(patchBody.icon) };
      await json(route, { ok: true, key: "python", topic: topicsState.python });
      return true;
    }
    if (path === "/api/knowledge/overview") {
      await json(route, {
        topics: {
          python: {
            ...topicsState.python,
            topic: "python",
            file_count: 3,
            total_chars: 2400,
            chunk_count: 10,
            last_evolved_at: 0,
            last_evolved_file: "",
            evolution_count: 2,
            last_high_freq_at: 0,
            high_freq_size: 120,
            last_any_update_at: Date.now() - 60_000,
          },
          rust_notes: {
            ...topicsState.rust_notes,
            topic: "rust_notes",
            file_count: 2,
            total_chars: 1100,
            chunk_count: 0,
            last_evolved_at: 0,
            last_evolved_file: "",
            evolution_count: 0,
            last_high_freq_at: 0,
            high_freq_size: 0,
            last_any_update_at: 0,
          },
          empty_box: {
            ...topicsState.empty_box,
            topic: "empty_box",
            file_count: 0,
            total_chars: 0,
            chunk_count: 0,
            last_evolved_at: 0,
            last_evolved_file: "",
            evolution_count: 0,
            last_high_freq_at: 0,
            high_freq_size: 0,
            last_any_update_at: 0,
          },
        },
        summary: {
          total_topics: 3,
          enabled_topics: 2,
          total_files: 5,
          total_chars: 3500,
          total_chunks: 10,
          total_evolutions: 2,
        },
      });
      return true;
    }
    return false;
  });

  await page.goto("/knowledge");
  await expect(page.getByText("已嵌入检索")).toBeVisible();
  await expect(page.getByText("待构建索引")).toBeVisible();
  await expect(page.getByText("待建索引", { exact: true })).toBeVisible();
  await expect(page.getByText("暂无文档")).toBeVisible();

  // Search no match -> reset filter restores all cards
  await page.getByPlaceholder("搜索领域名称...").fill("不存在的领域XYZ");
  await expect(page.getByText("没有匹配当前筛选条件的知识领域")).toBeVisible();
  await page.getByRole("button", { name: "重置筛选" }).click();
  await expect(page.getByRole("heading", { name: "Python 核心" })).toBeVisible();

  // Quick-edit topic name
  await page.getByRole("button", { name: "编辑「Python 核心」", exact: true }).click();
  const nameInput = page.locator("#new-topic-name");
  await expect(nameInput).toHaveValue("Python 核心");
  await nameInput.fill("Python 高级");
  await page.getByRole("button", { name: "保存修改" }).click();

  expect(patchBody).toMatchObject({ name: "Python 高级" });
  await expect(page.getByRole("heading", { name: "Python 高级" })).toBeVisible();
  expect(errors).toEqual([]);
});

test("Favorites uses 0-10 ScorePill, smooth collapse, scoped bulk selection, and preserves topic options", async ({ page }) => {
  const allFavorites = [
    {
      id: "fav-1",
      question: "GIL 对多线程 CPU 密集型任务有什么影响？",
      user_answer: "会导致同一进程同一时刻只有一个线程执行 Python 字节码。",
      reference_answer: "可改用 `multiprocessing` 或 C 扩展释放 GIL。",
      score: 8.8,
      assessment: "表达准确。",
      topic: "python",
      tags: ["并发"],
      created_at: "2026-12-01T10:00:00Z",
    },
    {
      id: "fav-2",
      question: "std::unique_ptr 与 std::shared_ptr 的开销差异？",
      user_answer: "shared_ptr 维护原子引用计数控制块。",
      reference_answer: "unique_ptr 零额外运行时开销。",
      score: 6.5,
      assessment: "可补充控制块合并 make_shared 优化。",
      topic: "cpp",
      tags: ["内存管理"],
      created_at: "2026-12-01T09:00:00Z",
    },
  ];

  const errors = await mockApi(page, async (path, route) => {
    if (path === "/api/favorites/tags") {
      await json(route, ["并发", "内存管理"]);
      return true;
    }
    if (path.startsWith("/api/favorites")) {
      const url = new URL(`http://127.0.0.1:4188${path}`);
      const topic = url.searchParams.get("topic") || "";
      const filtered = topic ? allFavorites.filter((item) => item.topic === topic) : allFavorites;
      await json(route, { items: filtered, total: filtered.length });
      return true;
    }
    return false;
  });

  await page.goto("/favorites");
  await expect(page.getByText("GIL 对多线程 CPU 密集型任务有什么影响？")).toBeVisible();
  await expect(page.getByText("8.8/10")).toBeVisible();
  await expect(page.getByText("6.5/10")).toBeVisible();

  // Smooth collapse container toggles data-open and aria-hidden cleanly
  const firstCollapse = page.locator(".sig-collapse-grid").first();
  await expect(firstCollapse).toHaveAttribute("data-open", "false");
  await expect(firstCollapse).toHaveAttribute("aria-hidden", "true");
  await page.getByRole("button", { name: "展开详情" }).first().click();
  await expect(firstCollapse).toHaveAttribute("data-open", "true");
  await expect(firstCollapse).toHaveAttribute("aria-hidden", "false");

  // Select all (2), then filter by topic -> bulk delete count scopes strictly to visible items (1)
  await page.getByRole("button", { name: "全选" }).click();
  await expect(page.getByRole("button", { name: "删除选中 (2)" })).toBeVisible();

  const topicSelect = page.getByLabel("按领域筛选");
  await topicSelect.selectOption("python");
  await expect(page.getByText("GIL 对多线程 CPU 密集型任务有什么影响？")).toBeVisible();
  await expect(page.getByText("std::unique_ptr 与 std::shared_ptr 的开销差异？")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "删除选中 (1)" })).toBeVisible();
  await expect(topicSelect.locator('option[value="cpp"]')).toHaveText("cpp");
  expect(errors).toEqual([]);
});

test("Review sync confirmation dialog keeps position: fixed and renders inside viewport", async ({ page }) => {
  const errors = await mockApi(page, async (path, route, method) => {
    if (path === "/api/interview/review/sync-session-1") {
      await json(route, {
        mode: "topic_drill",
        topic: "python",
        review: "整体回答条理清晰。",
        scores: [{ question_id: 1, score: 8, assessment: "回答准确。" }],
        questions: [{ id: 1, question: "解释 Python GIL 的作用机制？", difficulty: 3 }],
        transcript: [
          { role: "assistant", content: "解释 Python GIL 的作用机制？" },
          { role: "user", content: "同一时刻仅允许单线程执行字节码。" },
        ],
        overall: { avg_score: 8, summary: "掌握扎实。" },
        meta: {},
      });
      return true;
    }
    if (path === "/api/interview/rag-metrics/sync-session-1") {
      await json(route, []);
      return true;
    }
    if (path === "/api/interview/session/sync-session-1/learning") {
      await json(route, { note: "", acknowledged: false, training_active_seconds: 90 });
      return true;
    }
    if (path === "/api/interview/sync/sync-session-1" && method === "POST") {
      await json(route, { status: "synced", synced_at: "2026-12-05T12:00:00Z" });
      return true;
    }
    return false;
  });

  await page.setViewportSize({ width: 1280, height: 720 });
  await page.goto("/review/sync-session-1");
  await expect(page.getByRole("button", { name: "同步到画像" })).toBeVisible();

  await page.getByRole("button", { name: "同步到画像" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText("同步评估结果到画像")).toBeVisible();

  const position = await dialog.evaluate((el) => getComputedStyle(el).position);
  expect(position).toBe("fixed");

  const box = await dialog.boundingBox();
  const viewport = page.viewportSize()!;
  expect(box).not.toBeNull();
  expect(box!.x).toBeGreaterThanOrEqual(0);
  expect(box!.y).toBeGreaterThanOrEqual(0);
  expect(box!.x + box!.width).toBeLessThanOrEqual(viewport.width);
  expect(box!.y + box!.height).toBeLessThanOrEqual(viewport.height);

  await dialog.getByRole("button", { name: "确认同步" }).click();
  await expect(page.getByRole("button", { name: "已同步" })).toBeVisible();
  expect(errors).toEqual([]);
});

test("Training TopicCard renders mastery, due count badge, and mobile layout without overflow", async ({ page }) => {
  const errors = await mockApi(page, async (path, route) => {
    if (path === "/api/topics") {
      await json(route, {
        python: { name: "Python 核心", icon: "Terminal", enabled: true },
      });
      return true;
    }
    if (path === "/api/resume/status") {
      await json(route, { exists: false });
      return true;
    }
    if (path === "/api/profile") {
      await json(route, {
        topic_mastery: {
          python: { score: 82, last_assessed: "2026-12-04T08:00:00Z" },
        },
        stats: { total_sessions: 2, score_history: [] },
        weak_points: [],
      });
      return true;
    }
    if (path === "/api/profile/due-reviews") {
      await json(route, [
        { id: "r1", topic: "python" },
        { id: "r2", topic: "python" },
      ]);
      return true;
    }
    return false;
  });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/training?mode=topic_drill");
  await expect(page.getByText("选择训练领域")).toBeVisible();
  await expect(page.getByText("82/100")).toBeVisible();
  await expect(page.getByText("2 项到期")).toBeVisible();
  await expect(page.getByText("精准打击")).toBeVisible();

  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth,
  );
  expect(overflow).toBe(false);
  expect(errors).toEqual([]);
});

test("Sidebar cursor reticle stays pixel-centered on interactive buttons under hover and press scaling", async ({ page }) => {
  const errors = await mockApi(page, async (path, route) => {
    if (path === "/api/topics") {
      await json(route, { python: { name: "Python 核心", icon: "Terminal", enabled: true } });
      return true;
    }
    if (path === "/api/knowledge/overview") {
      await json(route, {
        topics: {},
        summary: {
          total_topics: 0,
          enabled_topics: 0,
          total_files: 0,
          total_chars: 0,
          total_chunks: 0,
          total_evolutions: 0,
        },
      });
      return true;
    }
    return false;
  });

  await page.setViewportSize({ width: 1280, height: 860 });
  await page.goto("/knowledge");

  const navBtn = page.locator("aside.sig-sidebar").getByRole("button", { name: "知识库" });
  await expect(navBtn).toBeVisible();
  const btnBox = (await navBtn.boundingBox())!;
  const targetX = Math.round(btnBox.x + btnBox.width / 2);
  const targetY = Math.round(btnBox.y + btnBox.height / 2);

  await page.mouse.move(targetX, targetY);
  const glow = page.locator(".cursor-glow");
  await expect(glow).toHaveClass(/is-interactive/);

  await expect.poll(async () => {
    const box = await glow.boundingBox();
    if (!box) return 999;
    const cx = box.x + box.width / 2;
    const cy = box.y + box.height / 2;
    return Math.hypot(cx - targetX, cy - targetY);
  }).toBeLessThan(1.5);

  await page.mouse.down();
  await expect(glow).toHaveClass(/is-pressed/);
  await expect.poll(async () => {
    const box = await glow.boundingBox();
    if (!box) return 999;
    const cx = box.x + box.width / 2;
    const cy = box.y + box.height / 2;
    return Math.hypot(cx - targetX, cy - targetY);
  }).toBeLessThan(1.5);
  await page.mouse.up();

  expect(errors).toEqual([]);
});

test("Sidebar header aligns seamlessly with system bar and keeps unified plumb line & legible typography", async ({ page }) => {
  const errors = await mockApi(page, async (path, route) => {
    if (path === "/api/profile") {
      await json(route, {
        name: "测试用户",
        summary: "三年后端开发经验",
        stats: { total_sessions: 3, score_history: [] },
        topic_mastery: { python: { score: 82, sessions: 3, trend: "up" } },
        weak_points: [],
        skills: {},
      });
      return true;
    }
    if (path === "/api/profile/due-reviews") {
      await json(route, []);
      return true;
    }
    return false;
  });

  await page.setViewportSize({ width: 1280, height: 860 });
  await page.addInitScript(() => {
    localStorage.setItem("theme", "light");
    localStorage.removeItem("sidebar-collapsed");
  });
  await page.goto("/profile");
  await expect(page.locator("aside.sig-sidebar")).toBeVisible();
  await expect(page.locator(".sig-system-bar")).toBeVisible();
  await page.waitForTimeout(450);

  const metrics = await page.evaluate(() => {
    const brand = document.querySelector(".sig-sidebar-brand")!;
    const sysBar = document.querySelector(".sig-system-bar")!;
    const subtitle = brand.querySelector(".sig-mono")!;
    const mascot = brand.querySelector("svg")!;
    const groupLabel = document.querySelector(".sig-sidebar-group-label")!;
    const groupIndex = document.querySelector(".sig-sidebar-group-index")!;
    const profileBtn = Array.from(document.querySelectorAll("aside.sig-sidebar nav button"))
      .find((el) => el.textContent?.includes("成长报告"))!;
    const profileIcon = profileBtn.querySelector("svg")!;

    const brandRect = brand.getBoundingClientRect();
    const sysRect = sysBar.getBoundingClientRect();
    const mascotRect = mascot.getBoundingClientRect();
    const labelRect = groupLabel.getBoundingClientRect();
    const indexRect = groupIndex.getBoundingClientRect();
    const iconRect = profileIcon.getBoundingClientRect();
    const asideRect = document.querySelector("aside.sig-sidebar")!.getBoundingClientRect();

    return {
      brandBottom: brandRect.bottom,
      sysBottom: sysRect.bottom,
      brandHeight: brandRect.height,
      sysHeight: sysRect.height,
      mascotLeft: mascotRect.left,
      labelLeft: labelRect.left,
      iconLeft: iconRect.left,
      rightEdgeOffset: asideRect.right - indexRect.right,
      navFontSize: parseFloat(getComputedStyle(profileBtn).fontSize),
      groupFontSize: parseFloat(getComputedStyle(groupLabel).fontSize),
      sysFontSize: parseFloat(getComputedStyle(sysBar).fontSize),
      subtitleFontSize: parseFloat(getComputedStyle(subtitle).fontSize),
      asideWidth: asideRect.width,
    };
  });

  expect(Math.abs(metrics.brandBottom - metrics.sysBottom)).toBeLessThanOrEqual(0.5);
  expect(Math.abs(metrics.brandHeight - metrics.sysHeight)).toBeLessThanOrEqual(0.5);
  expect(Math.abs(metrics.mascotLeft - metrics.labelLeft)).toBeLessThanOrEqual(1);
  expect(Math.abs(metrics.iconLeft - metrics.labelLeft)).toBeLessThanOrEqual(1);
  expect(metrics.navFontSize).toBeGreaterThanOrEqual(14);
  expect(metrics.groupFontSize).toBeGreaterThanOrEqual(12);
  expect(metrics.sysFontSize).toBeGreaterThanOrEqual(12);
  expect(metrics.subtitleFontSize).toBeGreaterThanOrEqual(11);
  expect(metrics.asideWidth).toBeGreaterThanOrEqual(256);

  await page.locator("aside.sig-sidebar").getByRole("button", { name: "Switch to dark mode" }).click();
  await expect(page.locator("html")).toHaveClass(/dark/);

  expect(errors).toEqual([]);
});
