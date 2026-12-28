# PubMedPulse 在线部署指南（大家都能用的公网版）

本指南介绍如何将 `pubmed-mail-digest` 部署到云端，获得一个 **所有人都能在浏览器打开的 HTTPS 网址**，并保证定时检索 PubMed 和发邮件 24 小时稳定运行。

---

## 第一步：把代码上传到 GitHub

在终端进入 `pubmed-mail-digest` 目录并初始化 Git 仓库：

```bash
cd pubmed-mail-digest
git init
git add .
git commit -m "feat: PubMedPulse online literature digest web app"
```

在 GitHub 新建一个仓库（例如 `pubmed-mail-digest`），然后执行推送：

```bash
git branch -M main
git remote add origin https://github.com/<你的用户名>/pubmed-mail-digest.git
git push -u origin main
```

---

## 第二步：选择一种云平台上线（推荐 Zeabur 或 Render）

### 方案一：Zeabur（推荐，国内访问快、支持常驻容器）

1. 登录 [Zeabur](https://zeabur.com)，点击 **Create Project** → **Deploy New Service** → **Git**，选择刚推送的 `pubmed-mail-digest` 仓库（会自动识别 `Dockerfile`）。
2. 在服务 **Settings → Volumes** 挂载持久化存储目录：`/app/data`（防止重启丢失订阅数据；或者直接绑定一个 PostgreSQL 并设置 `DATABASE_URL`）。
3. 在 **Variables** 添加环境变量：
   - `APP_TIMEZONE` = `Asia/Shanghai`
   - `ADMIN_PASSWORD` = `设置一个你的管理密码`（强烈建议设置，防止陌生人改你的发信箱）
   - `PUBLIC_BASE_URL` = `https://你的zeabur域名.zeabur.app`（生成域名后回来补上，用于邮件内退订链接）
4. 在 **Networking** 点击 **Generate Domain**，即可得到公网 HTTPS 网址分享给大家！

---

### 方案二：Render 免费版 + Neon 免费 PostgreSQL（完全 0 成本）

> Render 免费版在 15 分钟无访问后会休眠，且本地磁盘会重置。本仓库已内置 **PostgreSQL 支持** 和 **GitHub Actions 每 15 分钟自动唤醒 `/api/cron/tick`**，完美解决免费版休眠与数据持久化问题！

1. **创建免费数据库**：去 [Neon](https://neon.tech)（或 Supabase）免费建一个 PostgreSQL 数据库，复制它的 `DATABASE_URL` 连接串。
2. **部署网页**：登录 [Render](https://render.com) → **New +** → **Blueprint**，连接你的 GitHub 仓库（会自动读取仓库里的 `render.yaml`）。
3. 在 Render 环境变量中填入：
   - `DATABASE_URL` = 你的 Neon PostgreSQL 连接串
   - `PUBLIC_BASE_URL` = Render 分配给你的网址（如 `https://pubmed-mail-digest.onrender.com`）
4. **开启 GitHub Actions 定时唤醒**：
   - 打开你的 GitHub 仓库 → **Settings → Secrets and variables → Actions** → **New repository secret**：
     - `APP_URL`：填你的 Render 网址（如 `https://pubmed-mail-digest.onrender.com`）
     - `CRON_SECRET`：填你在 Render 环境变量里生成的 `CRON_SECRET` 值
   - 仓库里的 `.github/workflows/cron-trigger.yml` 会每 15 分钟自动调用 `/api/cron/tick`，唤醒服务并补发所有到点任务（带幂等去重，不会重复发信）。

---

### 方案三：Railway 一键部署

1. 登录 [Railway](https://railway.com) → **New Project** → **Deploy from GitHub repo**，选择 `pubmed-mail-digest`（已配置 `railway.json`）。
2. 在 Railway 添加一个 PostgreSQL 插件（会自动注入 `DATABASE_URL`），再设置 `ADMIN_PASSWORD` 和 `PUBLIC_BASE_URL` 即可。

---

## 第三步：上线后配置发信通道（1 分钟完成）

> **注意**：Render 免费版出于反垃圾邮件策略会封禁出站 SMTP 端口（25/465/587），因此 **Render 免费版请优先使用 Brevo 或 Resend HTTPS API（走 443 端口）**；自购 VPS / Zeabur 可直接使用传统 SMTP。

1. 在 [Brevo](https://app.brevo.com/) 免费注册（每天 300 封免费，无需自有域名），验证发件邮箱后生成一个 **API Key**。
2. 在 Render 环境变量中添加 `BREVO_API_KEY`（并确保 `SENDER_EMAIL` 为您在 Brevo 验证过的邮箱），或在网页右上角 **「发信邮箱设置」** 选择 **「Brevo HTTPS API」** 保存即可。
3. 回到首页，输入英文关键词 + 收件邮箱，点 **「立即试发一封」**，确认邮箱收到包含 **DOI** 与 **摘要** 的排版邮件即可分享给所有人使用！
