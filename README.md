# PubMedPulse · PubMed 文献关键词自动检索与定时推送网页

一个面向科研人员、临床医生及团队的开源网页应用：输入感兴趣的研究关键词（或高级 PubMed 检索式），设定推送周期（**每天 / 每周 / 每月 / 单次**）和收件邮箱，系统会定期自动检索 PubMed 最新文献，提取每篇论文的 **标题、作者、期刊、发表时间、DOI 链接与完整摘要（Abstract）**，排版成精美邮件发送。

## 核心功能

- **实时 PubMed 检索与预览**：支持多关键词 `AND / OR` 组合、`[tiab]` / 全字段检索、时间范围筛选、最新发表/相关性排序，也支持直接填写高级 PubMed 检索式。
- **DOI 与摘要整理**：自动解析 PubMed XML，提取 `DOI`（含 `https://doi.org/...` 跳转链接）、`PMID` 与结构化摘要（`BACKGROUND` / `METHODS` / `RESULTS` / `CONCLUSIONS`）。
- **灵活的定时推送**：支持 **每天**、**每周（自选星期几）**、**每月（1~28 日或月末最后一天）** 以及 **单次定时**，基于 APScheduler + SQLite 持久化，重启服务后自动恢复。
- **自动去重 & 空结果跳过**：每个订阅独立记录已推送过的 `PMID`，避免重复发送；无新增文献时可自动跳过。
- **人人可用（多用户/团队友好）**：任意访客只需填写自己的关键词、周期和邮箱即可创建订阅；邮件底部支持一键退订；支持通过 `ADMIN_PASSWORD` 保护管理员 SMTP 设置。
- **双模式运行**：
  - **模拟发信模式（默认）**：无需配置邮箱授权码即可立即体验，生成完整排版邮件并保存在「推送记录」中在线预览。
  - **真实 SMTP 发信**：内置 QQ 邮箱、163 邮箱、Gmail、Outlook 预设，填入授权码即可真实定时发信。

---

## 快速开始（本地运行）

```bash
cd pubmed-mail-digest
chmod +x start.sh
./start.sh
```

启动后在浏览器打开：http://127.0.0.1:8000

---

## 团队共享 / 服务器部署（让所有人都能访问）

### 方式一：使用 Docker Compose（推荐）

```bash
cd pubmed-mail-digest
cp .env.example .env
# 编辑 .env，填写 SMTP 发信账号、ADMIN_PASSWORD、PUBLIC_BASE_URL（如 https://pubmed.yourlab.org）
docker compose up -d --build
```

### 方式二：直接监听公网端口

```bash
cp .env.example .env
# 在 .env 中设置 HOST=0.0.0.0、PORT=8000、ADMIN_PASSWORD=你的管理密码
./start.sh
```

---

## 常见发信邮箱（SMTP）授权码获取

| 邮箱类型 | SMTP 服务器 | 端口 / 加密 | 密码说明 |
| :--- | :--- | :--- | :--- |
| **QQ 邮箱** | `smtp.qq.com` | `465` (SSL) | 邮箱「设置 → 账号」开启 SMTP 后生成的 **16 位授权码** |
| **163 邮箱** | `smtp.163.com` | `465` (SSL) | 邮箱「设置 → POP3/SMTP/IMAP」生成的 **客户端授权密码** |
| **Gmail** | `smtp.gmail.com` | `465` (SSL) | 开启两步验证后在 Google 账号安全性中生成的 **应用专用密码** |
| **Outlook** | `smtp.office365.com` | `587` (STARTTLS) | 邮箱密码或应用专用密码 |

> **提示**：可在 `.env` 或网页右上角「发信邮箱设置」中填写可选的 `NCBI_API_KEY`，将 PubMed API 速率限制从 3 次/秒提升至 10 次/秒。

---

## 数据来源与免责声明

本项目通过 NCBI 官方 PubMed E-utilities API 实时检索公开文献元数据与摘要。使用前请查阅并遵守 [NCBI PubMed Disclaimer](https://pubmed.ncbi.nlm.nih.gov/disclaimer/) 与 [NCBI Policies](https://www.ncbi.nlm.nih.gov/home/about/policies/)，并留意所检索论文的出版商版权与许可条款。
