import { expect, test, type Page, type Route } from "@playwright/test";

const testUser = {
  id: "shared-user-1",
  name: "共享用户",
  email: "shared@example.invalid",
  is_owner: false,
};

const json = (route: Route, value: unknown, status = 200) =>
  route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(value),
  });

async function mockApi(
  page: Page,
  handler: (path: string, route: Route, method: string) => Promise<boolean> | boolean,
) {
  await page.addInitScript((user) => {
    localStorage.setItem("token", "doc32-token");
    localStorage.setItem("user", JSON.stringify(user));
  }, testUser);

  await page.context().route("**/*", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.hostname !== "127.0.0.1") {
      await route.abort();
      return;
    }
    if (url.pathname === "/version") {
      await json(route, { git_sha: "doc32-contract" });
      return;
    }
    if (!url.pathname.startsWith("/api/")) {
      await route.continue();
      return;
    }
    const pathWithQuery = `${url.pathname}${url.search}`;
    if (await handler(pathWithQuery, route, req.method())) return;
    if (url.pathname === "/api/auth/me") return json(route, testUser);
    if (url.pathname === "/api/knowledge/rebuild-status") return json(route, { tasks: [] });
    if (url.pathname === "/api/assistant/welcome") return json(route, { message: null });
    if (url.pathname === "/api/assistant/history") return json(route, { messages: [] });
    if (url.pathname === "/api/knowledge/chunk-counts") return json(route, { counts: {}, total: 0 });
    return json(route, {});
  });

  const errors: string[] = [];
  page.on("pageerror", (err) => errors.push(err.message));
  return errors;
}

test("FE4-01/02/03/17: 内置与修改角标、恢复内置版本、差异化删除确认、隐藏列表与上传重命名/格式提示", async ({ page }) => {
  type CoreEntry = {
    filename: string;
    content: string;
    mtime: number;
    size: number;
    content_loaded: boolean;
    version: string;
    origin: "builtin" | "modified" | "custom";
    restorable: boolean;
  };

  let coreItems: CoreEntry[] = [
    {
      filename: "builtin.md",
      content: "# 内置文档\n原始内置内容",
      mtime: Date.now(),
      size: 24,
      content_loaded: true,
      version: "v-builtin",
      origin: "builtin",
      restorable: false,
    },
    {
      filename: "edited.md",
      content: "# 已修改文档\n用户的自定义修改",
      mtime: Date.now() - 60_000,
      size: 32,
      content_loaded: true,
      version: "v-edited",
      origin: "modified",
      restorable: true,
    },
    {
      filename: "custom.md",
      content: "# 我的笔记\n自定义内容",
      mtime: Date.now() - 120_000,
      size: 20,
      content_loaded: true,
      version: "v-custom",
      origin: "custom",
      restorable: false,
    },
  ];
  let hiddenItems: Array<{ filename: string; size: number }> = [
    { filename: "hidden-doc.md", size: 512 },
  ];
  let rebuildTasks: any[] = [];
  const confirms: string[] = [];
  const restoreCalls: Array<{ filename: string; ifMatch: string | null }> = [];
  const deleteCalls: string[] = [];

  page.on("dialog", async (dialog) => {
    confirms.push(dialog.message());
    await dialog.accept();
  });

  const errors = await mockApi(page, async (path, route, method) => {
    if (path === "/api/topics") {
      await json(route, {
        python: { name: "Python 核心", icon: "Terminal", dir: "python", enabled: true },
      });
      return true;
    }
    if (path === "/api/knowledge/overview") {
      await json(route, {
        is_shared_seed: true,
        topics: {
          python: {
            topic: "python",
            name: "Python 核心",
            icon: "Terminal",
            enabled: true,
            file_count: coreItems.length,
            total_chars: 100,
            chunk_count: 10,
            last_any_update_at: 0,
            last_updated: 0,
            builtin_updated_at: Date.now(),
            last_evolved_at: 0,
            last_evolved_file: "",
            evolution_count: 0,
            last_high_freq_at: 0,
            high_freq_size: 0,
            index_state: "ready",
            is_shared_seed: true,
            queue_position: null,
            last_error_request_id: null,
          },
        },
        summary: {
          total_topics: 1,
          enabled_topics: 1,
          total_files: coreItems.length,
          total_chars: 100,
          total_chunks: 10,
          total_evolutions: 0,
        },
      });
      return true;
    }
    if (path === "/api/knowledge/python/stats") {
      await json(route, {
        topic: "python",
        file_count: coreItems.length,
        total_chars: 100,
        chunk_count: 10,
        last_any_update_at: 0,
        last_updated: 0,
        builtin_updated_at: Date.now(),
        last_evolved_at: 0,
        last_evolved_file: "",
        evolution_count: 0,
        last_high_freq_at: 0,
        high_freq_size: 0,
        index_state: "ready",
        is_shared_seed: true,
      });
      return true;
    }
    if (path === "/api/knowledge/python/core" && method === "GET") {
      await json(route, coreItems);
      return true;
    }
    if (path === "/api/knowledge/python/hidden-builtins" && method === "GET") {
      await json(route, { items: hiddenItems });
      return true;
    }
    if (path.startsWith("/api/knowledge/python/core/") && path.endsWith("/restore") && method === "POST") {
      const filename = decodeURIComponent(
        path.slice("/api/knowledge/python/core/".length, -"/restore".length),
      );
      restoreCalls.push({ filename, ifMatch: route.request().headers()["if-match"] ?? null });
      if (filename === "edited.md") {
        coreItems = coreItems.map((item) =>
          item.filename === "edited.md"
            ? {
                ...item,
                content: "# 内置原版\n已恢复",
                version: "v-edited-restored",
                origin: "builtin",
                restorable: false,
              }
            : item,
        );
      } else if (filename === "hidden-doc.md") {
        hiddenItems = hiddenItems.filter((item) => item.filename !== "hidden-doc.md");
        coreItems = [
          ...coreItems,
          {
            filename: "hidden-doc.md",
            content: "# 恢复的内置文档",
            mtime: Date.now(),
            size: 512,
            content_loaded: true,
            version: "v-hidden-restored",
            origin: "builtin",
            restorable: false,
          },
        ];
      }
      rebuildTasks = [
        {
          task_id: "rebuild:shared-user-1:python",
          user_id: "shared-user-1",
          topic: "python",
          topic_name: "Python 核心",
          label: "重建 Python 核心 向量索引",
          state: "running",
          submitted_at: Date.now() / 1000,
          started_at: Date.now() / 1000,
          finished_at: 0,
          file_count: coreItems.length,
          retry_count: 0,
          max_retries: 2,
          error: "",
          message: "正在更新索引",
          progress_done: 1,
          progress_total: 2,
        },
      ];
      await json(route, { status: "ok", filename, task_id: "rebuild:shared-user-1:python" });
      return true;
    }
    if (path.startsWith("/api/knowledge/python/core/") && method === "DELETE") {
      const filename = decodeURIComponent(path.slice("/api/knowledge/python/core/".length));
      deleteCalls.push(filename);
      const removed = coreItems.find((item) => item.filename === filename);
      coreItems = coreItems.filter((item) => item.filename !== filename);
      if (removed && (removed.origin === "builtin" || removed.origin === "modified")) {
        hiddenItems = [...hiddenItems, { filename, size: removed.size }];
      }
      await json(route, { ok: true });
      return true;
    }
    if (path === "/api/knowledge/python/upload" && method === "POST") {
      coreItems = [
        ...coreItems,
        {
          filename: "dup (1).py",
          content: "print('ok')\n",
          mtime: Date.now(),
          size: 12,
          content_loaded: true,
          version: "v-py",
          origin: "custom",
          restorable: false,
        },
      ];
      await json(route, {
        ok: true,
        saved: ["dup (1).py"],
        saved_items: [{ saved_as: "dup (1).py", original_name: "dup.py", renamed: true }],
        skipped: [],
        rejected: [],
      });
      return true;
    }
    if (path === "/api/knowledge/python/high_freq") {
      await json(route, { content: "", mtime: 0, version: "hf1" });
      return true;
    }
    if (path === "/api/knowledge/rebuild-status") {
      await json(route, { tasks: rebuildTasks });
      return true;
    }
    return false;
  });

  // FE4-02: overview card shows 尚未更新 when last_updated is 0 even though builtin_updated_at is recent
  await page.goto("/knowledge");
  await expect(page.getByText("尚未更新")).toBeVisible();
  await page.getByRole("heading", { name: "Python 核心" }).click();
  await expect(page).toHaveURL(/\/knowledge\?topic=python/);

  // FE4-02: stats strip shows 尚未更新 for untouched builtin topic
  await expect(page.getByText("尚未更新")).toBeVisible();

  // FE4-01: badges & tooltip
  await expect(page.getByText("内置", { exact: true }).first()).toBeVisible();
  const modifiedBadge = page.getByText("已修改", { exact: true }).first();
  await expect(modifiedBadge).toBeVisible();
  await expect(modifiedBadge).toHaveAttribute(
    "title",
    "你修改过这份内置文档，之后内置版本的更新不会覆盖你的修改",
  );

  // FE4-17: upload input accepts .md,.txt,.py and displays updated hint
  const fileInput = page.locator('input[type="file"]');
  await expect(fileInput).toHaveAttribute("accept", /\.py/);
  await expect(fileInput).toHaveAttribute("accept", /\.txt/);
  await expect(page.getByText("新建与上传均支持 .md / .txt / .py")).toBeVisible();

  // FE4-03 + FE4-17: upload .py with collision rename shows saved_as in toast
  await fileInput.setInputFiles({
    name: "dup.py",
    mimeType: "text/x-python",
    buffer: Buffer.from("print('ok')\n", "utf-8"),
  });
  await expect(page.getByText(/已另存为「dup \(1\)\.py」/)).toBeVisible();

  // FE4-01: restore modified builtin via CoreFileEditor button
  await page.getByText("edited.md", { exact: true }).first().click();
  await page.getByRole("button", { name: "恢复内置版本" }).click();
  await expect.poll(() => restoreCalls).toContainEqual({ filename: "edited.md", ifMatch: "v-edited" });
  expect(confirms[0]).toContain("将丢弃你对「edited.md」的修改并恢复为内置版本");
  await expect(page.locator("textarea")).toHaveValue("# 内置原版\n已恢复");

  // FE4-01: hidden builtins collapsible list & one-click restore
  const hiddenToggle = page.getByRole("button", { name: /已隐藏的内置文档（1）/ });
  await expect(hiddenToggle).toBeVisible();
  await hiddenToggle.click();
  await expect(page.getByText("hidden-doc.md")).toBeVisible();
  await page.getByRole("button", { name: "恢复", exact: true }).click();
  await expect.poll(() => restoreCalls).toContainEqual({ filename: "hidden-doc.md", ifMatch: null });
  await expect(page.getByRole("button", { name: /已隐藏的内置文档/ })).toHaveCount(0);

  // FE4-01: delete confirmation differs for builtin vs custom
  await page.getByRole("button", { name: "删除 builtin.md" }).click();
  expect(confirms[1]).toContain("隐藏内置文档「builtin.md」");
  expect(confirms[1]).not.toContain("此操作不可撤销");

  await page.getByRole("button", { name: "删除 custom.md" }).click();
  expect(confirms[2]).toContain("此操作不可撤销");
  expect(deleteCalls).toEqual(["builtin.md", "custom.md"]);
  expect(errors).toEqual([]);
});

test("FE4-04..08 & FE4-13/15: 统一就绪标签、自动轮询、队列位次、单领域禁用、共享文案、诊断号与错误翻译", async ({ page }) => {
  let pythonState: "building" | "ready" = "building";
  let statusPolls = 0;
  const customCoreVersion = "v1";

  page.on("dialog", async (dialog) => {
    await dialog.accept();
  });

  const errors = await mockApi(page, async (path, route, method) => {
    if (path === "/api/workspace?day=" + new Date().toLocaleDateString("en-CA")) {
      await json(route, { targets: [], target: null, plan: null, topics: {}, profile: {}, recent_sessions: [] });
      return true;
    }
    if (path.startsWith("/api/workspace")) {
      await json(route, { targets: [], target: null, plan: null, topics: {}, profile: {}, recent_sessions: [] });
      return true;
    }
    if (path === "/api/topics") {
      await json(route, {
        python: { name: "Python 核心", icon: "Terminal", dir: "python", enabled: true },
        java: { name: "Java 后端", icon: "Coffee", dir: "java", enabled: true },
        custom_x: { name: "分布式架构", icon: "Layers", dir: "custom_x", enabled: true },
      });
      return true;
    }
    if (path === "/api/knowledge/overview") {
      await json(route, {
        is_shared_seed: true,
        topics: {
          python: {
            topic: "python",
            name: "Python 核心",
            icon: "Terminal",
            enabled: true,
            file_count: 5,
            total_chars: 2000,
            chunk_count: pythonState === "ready" ? 12 : 0,
            last_any_update_at: 0,
            last_updated: 0,
            evolution_count: 0,
            last_evolved_at: 0,
            last_evolved_file: "",
            last_high_freq_at: 0,
            high_freq_size: 0,
            index_state: pythonState,
            is_shared_seed: true,
            queue_position: null,
            last_error_request_id: null,
          },
          java: {
            topic: "java",
            name: "Java 后端",
            icon: "Coffee",
            enabled: true,
            file_count: 3,
            total_chars: 1500,
            chunk_count: 8,
            last_any_update_at: Date.now() - 300_000,
            last_updated: Date.now() - 300_000,
            evolution_count: 0,
            last_evolved_at: 0,
            last_evolved_file: "",
            last_high_freq_at: 0,
            high_freq_size: 0,
            index_state: "queued",
            is_shared_seed: true,
            queue_position: 3,
            last_error_request_id: null,
          },
          custom_x: {
            topic: "custom_x",
            name: "分布式架构",
            icon: "Layers",
            enabled: true,
            file_count: 1,
            total_chars: 300,
            chunk_count: 0,
            last_any_update_at: Date.now() - 600_000,
            last_updated: Date.now() - 600_000,
            evolution_count: 0,
            last_evolved_at: 0,
            last_evolved_file: "",
            last_high_freq_at: 0,
            high_freq_size: 0,
            index_state: "failed",
            is_shared_seed: true,
            queue_position: null,
            last_error_request_id: "req-fail-42",
          },
        },
        summary: {
          total_topics: 3,
          enabled_topics: 3,
          total_files: 9,
          total_chars: 3800,
          total_chunks: 20,
          total_evolutions: 0,
        },
      });
      return true;
    }
    if (path === "/api/knowledge/rebuild-status") {
      statusPolls += 1;
      await json(route, {
        tasks: [
          {
            task_id: "rebuild:shared-user-1:python",
            user_id: "shared-user-1",
            topic: "python",
            topic_name: "Python 核心",
            label: "重建 python 向量索引",
            state: pythonState === "building" ? "running" : "completed",
            submitted_at: Date.now() / 1000 - 30,
            started_at: Date.now() / 1000 - 20,
            finished_at: pythonState === "ready" ? Date.now() / 1000 : 0,
            file_count: 5,
            retry_count: 0,
            max_retries: 2,
            error: "",
            message: pythonState === "building" ? "正在嵌入向量" : "完成",
            progress_done: pythonState === "building" ? 2 : 5,
            progress_total: 5,
            queue_position: null,
            is_initial_seed_build: pythonState === "building",
            origin_request_id: null,
          },
          {
            task_id: "rebuild:shared-user-1:java",
            user_id: "shared-user-1",
            topic: "java",
            topic_name: "Java 后端",
            label: "重建 java 向量索引",
            state: "pending",
            submitted_at: Date.now() / 1000 - 10,
            started_at: 0,
            finished_at: 0,
            file_count: 3,
            retry_count: 0,
            max_retries: 2,
            error: "",
            message: "Source changed; follow-up rebuild queued",
            progress_done: 0,
            progress_total: 0,
            queue_position: 3,
            is_initial_seed_build: false,
            origin_request_id: null,
          },
          {
            task_id: "rebuild:shared-user-1:custom_x",
            user_id: "shared-user-1",
            topic: "custom_x",
            topic_name: "分布式架构",
            label: "重建 custom_x 向量索引",
            state: "failed",
            submitted_at: Date.now() / 1000 - 100,
            started_at: Date.now() / 1000 - 95,
            finished_at: Date.now() / 1000 - 90,
            file_count: 1,
            retry_count: 2,
            max_retries: 2,
            error: "TimeoutError",
            message: "失败",
            progress_done: 0,
            progress_total: 1,
            queue_position: null,
            is_initial_seed_build: false,
            origin_request_id: "req-fail-42",
          },
        ],
      });
      return true;
    }
    if (path === "/api/knowledge/custom_x/core" && method === "GET") {
      await json(route, [
        {
          filename: "arch.md",
          content: "# 初始内容",
          mtime: Date.now(),
          size: 16,
          content_loaded: true,
          version: customCoreVersion,
          origin: "custom",
          restorable: false,
        },
      ]);
      return true;
    }
    if (path === "/api/knowledge/custom_x/hidden-builtins") {
      await json(route, { items: [] });
      return true;
    }
    if (path === "/api/knowledge/custom_x/stats") {
      await json(route, {
        topic: "custom_x",
        file_count: 1,
        total_chars: 16,
        chunk_count: 0,
        last_any_update_at: Date.now(),
        last_updated: Date.now(),
        evolution_count: 0,
        last_evolved_at: 0,
        last_evolved_file: "",
        last_high_freq_at: 0,
        high_freq_size: 0,
        index_state: "failed",
        is_shared_seed: true,
      });
      return true;
    }
    if (path === "/api/knowledge/custom_x/high_freq") {
      await json(route, { content: "", mtime: 0, version: "hf1" });
      return true;
    }
    if (path === "/api/knowledge/custom_x/core/arch.md" && method === "PUT") {
      await json(route, { detail: "File changed since it was loaded; reload before saving." }, 409);
      return true;
    }
    return false;
  });

  // FE4-04 Welcome readiness banner
  await page.goto("/");
  await expect(page.getByText("首次构建内置知识库索引，约需数分钟；现在就可以开始训练，索引就绪后检索会更准。")).toBeVisible();
  await page.getByRole("button", { name: "关闭知识库状态提示" }).click();
  await expect(page.getByText("首次构建内置知识库索引，约需数分钟；现在就可以开始训练，索引就绪后检索会更准。")).toHaveCount(0);

  // FE4-04/06/07/08/13/15 on Knowledge overview
  await page.goto("/knowledge");
  await expect(page.getByText("准备中", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("排队中", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("失败", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("排队中（前面还有 2 个任务）").first()).toBeVisible();
  await expect(page.getByText("首次构建内置知识库索引，约需数分钟").first()).toBeVisible();
  await expect(page.getByText("分布式架构").first()).toBeVisible();

  // FE4-13: failed row clickable 诊断号 -> /diagnostics?request_id=req-fail-42
  const diagLink = page.getByRole("link", { name: /诊断号 req-fail-42/ }).first();
  await expect(diagLink).toHaveAttribute("href", "/diagnostics?request_id=req-fail-42");

  // FE4-07: python and java are building/queued so disabled, custom_x (failed) rebuild button stays ENABLED
  await expect(page.getByRole("button", { name: "重建「Python 核心」索引" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "重建「Java 后端」索引" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "重建「分布式架构」索引" })).toBeEnabled();

  // FE4-05: transition python from building -> ready and verify polling updates UI + toast
  pythonState = "ready";
  await expect.poll(() => statusPolls, { timeout: 6000 }).toBeGreaterThanOrEqual(2);
  await expect(page.getByText("「Python 核心」索引已更新，已可检索")).toBeVisible({ timeout: 6000 });
  await expect(page.getByText("可检索", { exact: true }).first()).toBeVisible();

  // Enter custom_x workspace: check FE4-08 shared-seed rebuild copy & FE4-15 409 Chinese error translation
  await page.getByRole("heading", { name: "分布式架构" }).click();
  await page.getByRole("button", { name: "向量索引" }).click();
  await expect(page.getByText("只重建我的修改与新增，内置部分由系统维护").first()).toBeVisible();
  await expect(page.getByText("清空后全部重嵌入")).toHaveCount(0);
  await page.keyboard.press("Escape");

  await page.locator("textarea").fill("# 本地修改触发 409");
  await page.getByRole("button", { name: "保存", exact: true }).click();
  await expect(page.getByText(/文件已被其他页面修改，请刷新后再保存/)).toBeVisible();
  expect(errors).toEqual([]);
});
