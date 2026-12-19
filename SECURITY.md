# 安全策略 / Security Policy

## 支持的版本 / Supported versions

只有 `main` 分支的最新代码会接收安全修复。

Only the latest code on the `main` branch receives security fixes.

## 报告漏洞 / Reporting a vulnerability

**请不要通过公开 Issue、Pull Request 或讨论区报告安全问题。**

请使用 GitHub 的私密漏洞报告功能：打开本仓库的 **Security** 页面，点击 **Report a vulnerability**。

报告中请尽量包含：

- 受影响的组件、接口或文件
- 复现步骤或概念验证（请只在你自己部署的实例上测试）
- 你认为可能造成的影响
- 可选：修复建议

我们会尽快确认收到并评估。修复发布之前，请不要公开漏洞细节。

**Please do not report security issues through public issues, pull requests or discussions.** Use GitHub's private vulnerability reporting instead (**Security → Report a vulnerability** on this repository). Include the affected component, reproduction steps (test only against your own deployment), the potential impact and, optionally, a suggested fix. Please keep details private until a fix is released.

## 部署安全提示 / Deployment notes

- 生产环境请保持 `APP_ENV=production`。此时应用会拒绝空的或公开的默认 `JWT_SECRET` / `DEFAULT_PASSWORD`，也会拒绝不安全的 CORS 配置。
- 不要把 `.env`、`data/` 目录或数据库文件提交到版本库，也不要打进镜像。
- 对外访问请通过反向代理并启用 HTTPS，不要把 9000 端口直接暴露到公网。详见 [DEPLOYMENT.md](DEPLOYMENT.md)。

- Keep `APP_ENV=production` in production. The app then refuses empty or public default `JWT_SECRET` / `DEFAULT_PASSWORD` values and unsafe CORS settings.
- Never commit `.env`, the `data/` directory or database files, and never bake them into images.
- Serve the app through a reverse proxy with HTTPS instead of exposing port 9000 directly. See [DEPLOYMENT.md](DEPLOYMENT.md).
