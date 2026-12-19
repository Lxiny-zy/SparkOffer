## 改动内容 / What

<!-- 这个 PR 做了什么，为什么要做。关联的 Issue：Closes #... -->
<!-- What does this PR change and why? Related issue: Closes #... -->

## 验证方式 / How was it tested

- [ ] `python -m pytest tests/`
- [ ] `python -m ruff check backend scripts tests --select E9,F --ignore F401,F811`
- [ ] `cd frontend && npm run lint && npm run build`
- [ ] `cd frontend && npm run test:browser`（涉及前端时 / for frontend changes）

## 检查清单 / Checklist

- [ ] 修复 Bug 时附带了测试 / Bug fixes include a test
- [ ] 有意修改提示词时，已更新 `tests/test_role_cards.py` 中的哈希 / Prompt changes update the hashes in `tests/test_role_cards.py`
- [ ] 没有提交密钥、`.env` 或用户数据 / No secrets, `.env` or user data committed
