# 参与贡献 / Contributing

感谢你愿意参与 SparkOffer！本文说明如何搭建开发环境、提交改动，以及代码里需要遵守的几条约定。

Thanks for your interest in SparkOffer! English summary at the end.

## 提交 Issue

- **Bug**：请使用 Bug 模板，写清复现步骤、期望行为和实际行为，并附上环境信息（部署方式、浏览器、模型供应商）。界面报错卡片上如果有 `request_id`，请一并附上。
- **功能建议**：请先说明你要解决的问题，再说你设想的方案。
- **安全漏洞**：请不要公开提 Issue，按 [SECURITY.md](SECURITY.md) 私下报告。

## 开发环境

```bash
# 后端（仓库根目录，Python 3.11）
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env          # 设置 APP_ENV=development，并填写模型配置
uvicorn backend.main:app --reload --port 8000

# 前端（Node.js 22）
cd frontend
npm install
npm run dev
```

## 提交 Pull Request 之前

请在本地跑通与 CI 相同的检查：

```bash
python -m ruff check backend scripts tests --select E9,F --ignore F401,F811
python -m pytest tests/

cd frontend
npm run lint
npm run build
npm run test:browser          # 需先 npx playwright install chromium
```

- 一个 PR 只做一件事；改动较大时，建议先开 Issue 讨论方案。
- 修复 Bug 时请附上能复现该问题的测试。
- 提交信息沿用 [Conventional Commits](https://www.conventionalcommits.org/) 风格，例如 `fix(rag): ...`、`feat(frontend): ...`、`docs: ...`。
- 不要提交 `.env`、`data/` 下的用户数据、数据库文件或任何密钥。

## 代码约定

更完整的说明见 [CLAUDE.md](CLAUDE.md) 和 [docs/architecture.md](docs/architecture.md)。最重要的几条：

- **用户数据路径**：涉及写入用户数据时，一律通过 `backend/config.py` 中的 `settings.user_data_dir(user_id)` 等辅助函数取得路径，不要手动拼接。
- **模型调用**：通过 `llm_provider` / `channel_manager` 调用 LLM 与 Embedding，不要直接调用厂商 SDK，否则会绕过故障切换和冷却机制。
- **提示词**：所有提示词放在 `backend/prompts/`。静态前缀中不能包含 `{var}` 之类的动态占位符。`tests/test_role_cards.py` 锁定了每段提示词的 SHA-256；有意修改提示词时，请在同一个提交里更新对应的哈希。
- **异步路径中的同步代码**：用 `asyncio.to_thread` 包装并设置超时，不要阻塞事件循环。
- **流式接口**：使用 `backend/utils/sse_helpers.py` 提供的封装，保证心跳和逐条增量输出的约定不变。
- **时间戳**：统一按 UTC 存储和比较。

## 许可证

提交贡献即表示你同意你的贡献以本项目的 [AGPL-3.0-only](LICENSE) 许可证发布。

---

## English summary

- **Issues**: use the templates; include reproduction steps and the `request_id` from the error card if there is one. Report security issues privately (see [SECURITY.md](SECURITY.md)).
- **Setup**: Python 3.11 (`pip install -r requirements.txt -r requirements-dev.txt`, `uvicorn backend.main:app --reload`) and Node.js 22 (`cd frontend && npm install && npm run dev`). Set `APP_ENV=development` in `.env` for local work.
- **Before opening a PR**: run `ruff check` (same flags as above), `pytest tests/`, and `npm run lint && npm run build && npm run test:browser` in `frontend/`. Keep PRs focused, add a test for bug fixes, and use Conventional Commits.
- **Conventions**: derive user-data paths via `settings.user_data_dir(...)`; call models only through `llm_provider` / `channel_manager`; keep prompts in `backend/prompts/` with no dynamic placeholders in static prefixes, and update the hashes in `tests/test_role_cards.py` when you intentionally change a prompt; wrap sync code with `asyncio.to_thread` plus a timeout; use the SSE helpers for streaming endpoints; store timestamps in UTC. See [CLAUDE.md](CLAUDE.md) for the full guide.
- **License**: contributions are accepted under [AGPL-3.0-only](LICENSE).
