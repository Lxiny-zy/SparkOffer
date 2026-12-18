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

  await expect(page.getByText("试着推一遍", { exact: true })).toBeVisible();
  await expect(page.getByText("原理链条", { exact: true })).toHaveCount(0);

  // Ordered-list 3-layer answer parses cleanly without dangling "2." / "3." markers
  await page.getByRole("button", { name: "查看答案" }).click();
  const answerSection = page.locator("section", { hasText: "推演答案" }).last();
  await expect(page.getByText("01 结论")).toBeVisible();
  await expect(page.getByText("02 机制")).toBeVisible();
  await expect(page.getByText("03 易错点")).toBeVisible();
  await expect(answerSection).not.toContainText("2.");
  await expect(answerSection).not.toContainText("3.");
  await expect(page.locator(".katex").first()).toBeVisible();
  await expect(page.getByText("原理链条", { exact: true })).toHaveCount(0);

  // Multi-line $$...$$ in 原理链条 renders .katex-display instead of splitting into bullet lines
  await page.getByRole("button", { name: "展开场景推演与原理链条" }).click();
  await expect(page.getByText("场景与推演", { exact: true })).toBeVisible();
  await expect(page.getByText("原理链条", { exact: true })).toBeVisible();
  await expect(page.getByText("记忆口诀", { exact: true })).toBeVisible();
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
  await expect(page.getByText("试着推一遍", { exact: true })).toBeVisible();
  await expect(page.getByText("本轮卡片已全部标记")).toHaveCount(0);
  await expect(page.locator("aside.sig-workspace-rail")).toContainText("0/1");
  await page.getByRole("button", { name: "返回本轮全部卡片" }).click();
  await expect(page.getByText("01 / 02")).toBeVisible();
  expect(errors).toEqual([]);
});

test("Knowledge training depth modes, follow-up tutor, export, and clear dialog", async ({ page }) => {
  const savedCards = [
    {
      id: "kt-basic-1",
      topic: "docker",
      title: "tmpfs 速记区分",
      question: "volume、bind mount、tmpfs 哪个容器停止即丢失？",
      answer: "**一句话定义**：tmpfs 是内存临时盘。\n**关键区分**：只有 tmpfs 存在内存里，停即清空。\n**易混点**：不要放持久化数据库。",
      knowledge: "- **tmpfs**：内存临时盘\n- **volume**：磁盘持久卷",
      example: "✅ 适合：临时缓存\n❌ 误用：数据库文件",
      mnemonic: "volume 传家、bind 借用、tmpfs 草稿",
      tags: ["Docker"],
      depth: "basic",
      familiarity: "",
      follow_ups: [],
      source_refs: [{ filename: "docker.md", header_path: "Docker > tmpfs" }],
    },
    {
      id: "kt-iv-1",
      topic: "docker",
      title: "面试如何答 tmpfs 选型",
      question: "容器临时缓存你会怎么选挂载方式？",
      answer:
        "**开场定调**：我会选 `tmpfs`，直接存内存且停即清空。\n" +
        "**展开阐述**：相比 `volume` 落盘，它绕过 `overlayfs` 写层，读写更快也不会脏镜像层。\n" +
        "**取舍与踩坑**：上线必须设 `tmpfs-size` 上限防止吃光内存。\n" +
        "**追问预判**：面试官可能接着问：--tmpfs 和 --mount 区别？ → 后者能显式声明大小上限。",
      knowledge: "- 1. 先定调：临时用 tmpfs\n- 2. 讲原理：绕开写层\n- 3. 补避坑：设大小上限",
      example: "“线上我会用 `--mount type=tmpfs,target=/app/cache,tmpfs-size=100m` 显式锁死上限。”",
      mnemonic: "先说不落盘，再讲快，最后补上限",
      tags: ["Docker", "面试表达"],
      depth: "interview_expression",
      familiarity: "",
      follow_ups: [],
      source_refs: [{ filename: "docker.md", header_path: "Docker > tmpfs" }],
    },
    {
      id: "kt-iv-legacy",
      topic: "docker",
      title: "RRF 倒数排名融合",
      question: "RRF 是如何融合两路检索结果的？",
      answer: "**结论**：按排名倒数求和。\n**机制**：`score = 1/(60+rank)`。\n**易错点**：丢弃原始分数幅度。",
      knowledge: "RRF 只看名次，不直接比较原始分数。",
      example: "```python\ndef rrf(x): return x\n```",
      mnemonic: "",
      tags: ["RAG"],
      depth: "interview_expression",
      familiarity: "",
      follow_ups: [],
      source_refs: [{ filename: "rag.md", header_path: "RRF" }],
    },
  ];
  let clearedQuery = "";
  let deletedFollowupId = "";
  const errors = await mockApi(page, async (path, route, method) => {
    if (path === "/api/knowledge-training/availability") {
      await json(route, {
        topics: {
          docker: { name: "Docker", icon: "Box", enabled: true, file_count: 1, chunk_count: 4, available: true, due_count: 0, saved_count: 2 },
        },
      });
      return true;
    }
    if (path.startsWith("/api/knowledge-training/cards/saved")) {
      await json(route, { items: savedCards, total: savedCards.length });
      return true;
    }
    if (path === "/api/knowledge-training/cards/kt-iv-1/followup" && method === "POST") {
      const body = route.request().postDataJSON() as { question: string };
      const entry = {
        id: "fu-abc12345",
        question: body.question,
        answer: "就像桌面上的**草稿纸**，写起来快但下课就收走。\n\n**一句话记法**：草稿纸进内存，档案进硬盘。",
        created_at: "2026-12-17T11:30:00+00:00",
      };
      const updated = { ...savedCards[1], follow_ups: [entry] };
      const sseBody = [
        `data: ${JSON.stringify({ type: "content", delta: "就像桌面上的**草稿纸**" })}`,
        `data: ${JSON.stringify({ type: "complete", terminal: "success", data: { followup: entry, card: updated } })}`,
        `data: ${JSON.stringify({ type: "done", terminal: "success" })}`,
        "",
      ].join("\n\n");
      await route.fulfill({ status: 200, contentType: "text/event-stream", body: sseBody });
      return true;
    }
    if (path.startsWith("/api/knowledge-training/cards/kt-iv-1/followup/") && method === "DELETE") {
      deletedFollowupId = path.split("/").pop() || "";
      await json(route, { card: { ...savedCards[1], follow_ups: [] } });
      return true;
    }
    if ((path === "/api/knowledge-training/cards" || path.startsWith("/api/knowledge-training/cards?")) && method === "DELETE") {
      clearedQuery = new URL(route.request().url()).search;
      await json(route, { deleted: 2 });
      return true;
    }
    return false;
  });

  await page.goto("/knowledge-training?source=scatter&topic=docker");
  // Empty state exposes 3 selectable depth preview cards and updates context bar & CTA
  await expect(page.getByRole("group", { name: "选择训练深度卡片样式" })).toBeVisible();
  await page.getByRole("button", { name: /面试表达/ }).first().click();
  await expect(page.getByRole("button", { name: "按「面试表达」开始训练" })).toBeVisible();

  await page.getByRole("button", { name: /已保存/ }).click();
  // Basic card renders quick-recall headings and side-by-side do/don't pair
  await expect(page.getByText("速记提问", { exact: true })).toBeVisible();
  await expect(page.getByText("先想一想", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "展开记忆提示" }).click();
  await expect(page.getByText("适合使用", { exact: true })).toBeVisible();
  await expect(page.getByText("常见误用", { exact: true })).toBeVisible();

  // Filter by depth -> 面试表达
  await page.getByRole("group", { name: "深度筛选" }).getByRole("button", { name: "面试表达" }).click();
  await expect(page.getByText("面试官提问", { exact: true })).toBeVisible();
  await expect(page.getByText(/建议口述 ~\d+s/)).toBeVisible();
  await page.getByRole("button", { name: "查看 3 步提词卡" }).click();
  await expect(page.getByText("3 步提词骨架", { exact: true })).toBeVisible();
  await expect(page.getByText("01 · 先定调", { exact: true })).toBeVisible();
  await expect(page.getByText("加分衔接句", { exact: true })).toBeVisible();

  // Answer auto-collapses hints in test mode, reveals spoken layers, supports 挖空默背 cloze recall, and keeps 追问预判 collapsed
  await page.getByRole("button", { name: "查看答案" }).click();
  await expect(page.getByText("3 步提词骨架", { exact: true })).toHaveCount(0);
  await expect(page.getByText("01 开场定调")).toBeVisible();
  await expect(page.getByText("--tmpfs 和 --mount 区别")).toHaveCount(0);

  await page.getByRole("button", { name: "挖空默背" }).click();
  const clozeTargets = page.locator('[data-cloze-target="true"]');
  expect(await clozeTargets.count()).toBeGreaterThanOrEqual(4);
  await clozeTargets.first().click();
  await expect(clozeTargets.first()).toHaveAttribute("data-cloze-open", "true");
  await page.getByRole("button", { name: "全部重遮" }).click();
  await expect(clozeTargets.first()).not.toHaveAttribute("data-cloze-open", "true");
  await page.getByRole("button", { name: "退出挖空" }).click();
  await expect(clozeTargets).toHaveCount(0);

  await page.getByRole("button", { name: /二阶自测：面试官可能这样追问/ }).click();
  await expect(page.getByText(/--tmpfs 和 --mount 区别/)).toBeVisible();

  // Legacy interview_expression card keeps neutral headings instead of mislabeling code block as 加分衔接句
  await page.getByRole("button", { name: /RRF 倒数排名融合/ }).click();
  await expect(page.getByText("旧版", { exact: true }).first()).toBeVisible();
  await page.getByRole("button", { name: "展开知识提示" }).click();
  await expect(page.getByText("例子", { exact: true })).toBeVisible();
  await expect(page.getByText("加分衔接句", { exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: /面试如何答 tmpfs 选型/ }).click();

  // Follow-up streaming tutor + quick chip + delete
  await page.getByRole("button", { name: /追问记忆助教/ }).click();
  await page.getByRole("button", { name: "打个日常生活中的比方帮我理解" }).click();
  await expect(page.getByText(/草稿纸进内存，档案进硬盘/)).toBeVisible();
  await expect(page.locator("aside.sig-workspace-rail")).toContainText("1 条追问");

  // Export Markdown & Anki TSV trigger downloads without error
  const mdDownloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "导出 .md" }).click();
  const mdDownload = await mdDownloadPromise;
  expect(mdDownload.suggestedFilename()).toMatch(/\.md$/);

  const tsvDownloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "Anki .tsv" }).click();
  const tsvDownload = await tsvDownloadPromise;
  expect(tsvDownload.suggestedFilename()).toMatch(/\.tsv$/);

  // Delete follow-up note
  await page.getByRole("button", { name: "删除追问笔记" }).click();
  await expect(page.getByText(/草稿纸进内存，档案进硬盘/)).toHaveCount(0);
  expect(deletedFollowupId).toBe("fu-abc12345");

  // Explicit clear dialog deletes only after user clicks confirmation
  await page.getByRole("button", { name: "清空旧卡" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.getByRole("button", { name: /仅清空「Docker」模块/ }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(clearedQuery).toBe("?topic=docker");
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
