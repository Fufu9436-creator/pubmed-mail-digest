(() => {
  const state = {
    queryMode: "keywords", // "keywords" | "raw"
    keywords: [],
    freq: "daily", // "daily" | "weekly" | "monthly" | "once"
    daysOfWeek: ["mon"],
    presets: {},
    settings: null,
    adminProtected: false,
    lastSearchArticles: [],
    logsCache: [],
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(msg, type = "info") {
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    $("toast-container").appendChild(el);
    setTimeout(() => el.remove(), 3800);
  }

  async function api(url, options = {}) {
    const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
    const adminPass = sessionStorage.getItem("pubmed_admin_pass");
    if (adminPass) headers["X-Admin-Password"] = adminPass;
    const resp = await fetch(url, { ...options, headers });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || `请求失败 (${resp.status})`);
    }
    return data;
  }

  // Tabs
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".nav-tab").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      const tab = btn.dataset.tab;
      $(`tab-${tab}`).classList.add("active");
      if (tab === "subscriptions") loadSubscriptions();
      if (tab === "logs") loadLogs();
    });
  });

  // Query Mode Switch
  document.querySelectorAll("#query-mode-switch .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#query-mode-switch .seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.queryMode = btn.dataset.qmode;
      $("keyword-mode-box").classList.toggle("hidden", state.queryMode !== "keywords");
      $("raw-mode-box").classList.toggle("hidden", state.queryMode !== "raw");
      updateQueryPreview();
    });
  });

  // Keyword Chips
  function renderKeywordChips() {
    const wrap = $("keyword-chips");
    wrap.innerHTML = state.keywords
      .map(
        (kw, idx) =>
          `<span class="kw-chip">${escapeHtml(kw)}<button type="button" data-idx="${idx}" title="移除">&times;</button></span>`
      )
      .join("");
    wrap.querySelectorAll("button").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.keywords.splice(Number(btn.dataset.idx), 1);
        renderKeywordChips();
        updateQueryPreview();
      });
    });
    updateQueryPreview();
  }

  function addKeyword(raw) {
    const parts = raw
      .split(/[,，;\n]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    let added = false;
    parts.forEach((p) => {
      if (!state.keywords.includes(p)) {
        state.keywords.push(p);
        added = true;
      }
    });
    if (added) renderKeywordChips();
  }

  $("keyword-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === ",") {
      e.preventDefault();
      const val = e.target.value.trim();
      if (val) {
        addKeyword(val);
        e.target.value = "";
      }
    } else if (e.key === "Backspace" && !e.target.value && state.keywords.length) {
      state.keywords.pop();
      renderKeywordChips();
    }
  });

  $("keyword-input").addEventListener("blur", (e) => {
    const val = e.target.value.trim();
    if (val) {
      addKeyword(val);
      e.target.value = "";
    }
  });

  document.querySelectorAll(".example-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      state.keywords = [];
      addKeyword(chip.dataset.kws);
      searchPubMed();
    });
  });

  ["opt-operator", "opt-field", "raw-query-input"].forEach((id) => {
    $(id).addEventListener("input", updateQueryPreview);
    $(id).addEventListener("change", updateQueryPreview);
  });

  function getQueryPayload() {
    const pending = $("keyword-input").value.trim();
    if (state.queryMode === "keywords" && pending) {
      addKeyword(pending);
      $("keyword-input").value = "";
    }
    if (state.queryMode === "raw") {
      const minIfRaw = $("raw-opt-min-if").value;
      return {
        keywords: [],
        operator: "AND",
        field: "tiab",
        raw_query: $("raw-query-input").value.trim(),
        days_back: Number($("raw-opt-days").value),
        max_results: Number($("raw-opt-max").value),
        sort_by: $("raw-opt-sort").value,
        min_impact_factor: minIfRaw ? Number(minIfRaw) : null,
      };
    }
    const minIfVal = $("opt-min-if").value;
    return {
      keywords: [...state.keywords],
      operator: $("opt-operator").value,
      field: $("opt-field").value,
      raw_query: null,
      days_back: Number($("opt-days").value),
      max_results: Number($("opt-max").value),
      sort_by: $("opt-sort").value,
      min_impact_factor: minIfVal ? Number(minIfVal) : null,
    };
  }

  function updateQueryPreview() {
    const el = $("effective-query-preview");
    if (state.queryMode === "raw") {
      const rq = $("raw-query-input").value.trim();
      el.textContent = rq || "（请输入 PubMed 高级检索式）";
      return;
    }
    if (!state.keywords.length) {
      el.textContent = "（请输入关键词）";
      return;
    }
    const op = $("opt-operator").value;
    const field = $("opt-field").value;
    const formatted = state.keywords.map((kw) => {
      if (kw.includes("[") || kw.startsWith("(")) return kw;
      const quoted = kw.includes(" ") ? `"${kw}"` : kw;
      return field === "tiab" ? `${quoted}[tiab]` : quoted;
    });
    el.textContent = formatted.join(` ${op} `);
  }

  // PubMed Search
  async function searchPubMed() {
    const payload = getQueryPayload();
    if (!payload.keywords.length && !payload.raw_query) {
      showToast("请先输入检索关键词或高级检索式", "error");
      return;
    }
    const btn = $("btn-search-pubmed");
    btn.disabled = true;
    btn.textContent = "正在检索 PubMed...";
    try {
      const res = await api("/api/pubmed/search", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      state.lastSearchArticles = res.articles || [];
      $("effective-query-preview").textContent = res.effective_query;
      $("results-summary").textContent = `PubMed 共命中 ${res.total_count} 篇文献，当前展示前 ${res.returned_count} 篇`;
      renderArticles(state.lastSearchArticles);
      if (!$("sub-subject").value.trim()) {
        const label = payload.keywords.length ? payload.keywords.join(" / ") : "PubMed 文献";
        $("sub-subject").placeholder = `【PubMed 文献速递】${label}`;
      }
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "检索 PubMed 预览";
    }
  }

  function renderArticles(articles) {
    const container = $("articles-container");
    if (!articles.length) {
      container.innerHTML = `
        <div class="empty-state">
          <div class="empty-icon">🔍</div>
          <div class="empty-title">未检索到匹配的 PubMed 文献</div>
          <div class="empty-sub">建议放宽时间范围、切换为 OR 组合或更换英文关键词重试</div>
        </div>`;
      return;
    }

    container.innerHTML = articles
      .map((art, idx) => {
        const authors = art.authors.length
          ? art.authors.slice(0, 6).join(", ") + (art.authors.length > 6 ? ", et al." : "")
          : "未知作者";
        const doiHtml = art.doi
          ? `<a class="badge-doi" href="${escapeHtml(art.doi_url)}" target="_blank" rel="noopener">DOI: ${escapeHtml(art.doi)}</a>
             <button type="button" class="badge-copy" data-copy="${escapeHtml(art.doi)}">复制 DOI</button>`
          : `<span class="badge-copy">暂无 DOI</span>`;
        const ifHtml = art.impact_factor !== null && art.impact_factor !== undefined
          ? `<span class="badge-if">IF ≈ ${Number(art.impact_factor).toFixed(2)}</span>`
          : "";
        const relHtml = art.relevance_score !== null && art.relevance_score !== undefined
          ? `<span class="badge-rel">相关度 ${art.relevance_score}%</span>`
          : "";
        const isLong = art.abstract.length > 360;
        return `
          <article class="article-card">
            <h4 class="article-title">
              <a href="${escapeHtml(art.pubmed_url)}" target="_blank" rel="noopener">${idx + 1}. ${escapeHtml(art.title)}</a>
            </h4>
            <div class="article-meta">${escapeHtml(authors)} · <em>${escapeHtml(art.journal)}</em> · ${escapeHtml(art.pub_date)}</div>
            <div class="article-badges">
              ${doiHtml}
              <a class="badge-pmid" href="${escapeHtml(art.pubmed_url)}" target="_blank" rel="noopener">PMID: ${escapeHtml(art.pmid)}</a>
              ${ifHtml}
              ${relHtml}
            </div>
            <div class="article-abstract ${isLong ? "collapsed" : ""}" id="abs-${idx}">${escapeHtml(art.abstract)}</div>
            ${isLong ? `<button type="button" class="toggle-abs-btn" data-abs="abs-${idx}">展开完整摘要</button>` : ""}
          </article>
        `;
      })
      .join("");

    container.querySelectorAll("[data-copy]").forEach((btn) => {
      btn.addEventListener("click", () => {
        navigator.clipboard?.writeText(btn.dataset.copy);
        showToast(`已复制 DOI: ${btn.dataset.copy}`, "success");
      });
    });

    container.querySelectorAll(".toggle-abs-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const box = $(btn.dataset.abs);
        const collapsed = box.classList.toggle("collapsed");
        btn.textContent = collapsed ? "展开完整摘要" : "收起摘要";
      });
    });
  }

  $("btn-search-pubmed").addEventListener("click", searchPubMed);

  // Schedule frequency tabs
  document.querySelectorAll(".freq-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".freq-tab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.freq = btn.dataset.freq;
      $("sched-recurring-box").classList.toggle("hidden", state.freq === "once");
      $("sched-once-box").classList.toggle("hidden", state.freq !== "once");
      $("sched-weekly-days").classList.toggle("hidden", state.freq !== "weekly");
      $("sched-monthly-day").classList.toggle("hidden", state.freq !== "monthly");
    });
  });

  document.querySelectorAll(".day-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      btn.classList.toggle("active");
      state.daysOfWeek = Array.from(document.querySelectorAll(".day-pill.active")).map(
        (el) => el.dataset.day
      );
    });
  });

  function formatLocalDatetimeInput(dt) {
    const pad = (n) => String(n).padStart(2, "0");
    return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}T${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
  }

  function initDefaultOnceTime() {
    const dt = new Date(Date.now() + 5 * 60 * 1000);
    $("opt-run-at").value = formatLocalDatetimeInput(dt);
  }

  $("btn-plus-2min").addEventListener("click", () => {
    $("opt-run-at").value = formatLocalDatetimeInput(new Date(Date.now() + 2 * 60 * 1000));
  });

  $("btn-tomorrow-9").addEventListener("click", () => {
    const dt = new Date(Date.now() + 24 * 3600 * 1000);
    dt.setHours(9, 0, 0, 0);
    $("opt-run-at").value = formatLocalDatetimeInput(dt);
  });

  // Restore user email from localStorage
  const savedEmail = localStorage.getItem("pubmed_user_email");
  if (savedEmail) {
    $("sub-recipients").value = savedEmail;
    $("sub-filter-email").value = savedEmail;
  }

  // Create subscription
  $("subscribe-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const qPayload = getQueryPayload();
    if (!qPayload.keywords.length && !qPayload.raw_query) {
      showToast("请先输入检索关键词", "error");
      return;
    }
    const recipientsRaw = $("sub-recipients").value.trim();
    if (!recipientsRaw) {
      showToast("请填写收件人邮箱", "error");
      return;
    }
    localStorage.setItem("pubmed_user_email", recipientsRaw);

    const payload = {
      ...qPayload,
      recipients: recipientsRaw,
      subject: $("sub-subject").value.trim() || null,
      custom_note: $("sub-note").value.trim(),
      dedupe_sent: $("opt-dedupe").checked,
      skip_if_empty: $("opt-skip-empty").checked,
      attach_docx: $("opt-attach-docx").checked,
      schedule_type: state.freq,
      time_of_day: state.freq === "once" ? null : $("opt-time-of-day").value,
      days_of_week: state.freq === "weekly" ? state.daysOfWeek : [],
      day_of_month: state.freq === "monthly" ? $("opt-month-day").value : null,
      run_at: state.freq === "once" ? $("opt-run-at").value : null,
    };

    const btn = $("btn-create-sub");
    btn.disabled = true;
    btn.textContent = "正在创建订阅...";
    try {
      const created = await api("/api/subscriptions", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      showToast(`订阅创建成功！周期：${created.schedule_display}`, "success");
      loadSubscriptions();
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "创建定时订阅";
    }
  });

  // Send Test Digest Now
  $("btn-send-test").addEventListener("click", async () => {
    const qPayload = getQueryPayload();
    if (!qPayload.keywords.length && !qPayload.raw_query) {
      showToast("请先输入检索关键词", "error");
      return;
    }
    const recipientsRaw = $("sub-recipients").value.trim();
    if (!recipientsRaw) {
      showToast("请先填写收件人邮箱", "error");
      return;
    }
    localStorage.setItem("pubmed_user_email", recipientsRaw);

    const btn = $("btn-send-test");
    btn.disabled = true;
    btn.textContent = "正在检索并发送...";
    try {
      const log = await api("/api/pubmed/send-test", {
        method: "POST",
        body: JSON.stringify({
          ...qPayload,
          recipients: recipientsRaw,
          subject: $("sub-subject").value.trim() || null,
          custom_note: $("sub-note").value.trim(),
          attach_docx: $("opt-attach-docx").checked,
        }),
      });
      const modeText = log.delivery_mode === "mock"
        ? "已生成模拟邮件（请预览）"
        : `已通过 ${log.delivery_mode.toUpperCase()} 真实发送`;
      showToast(`${modeText}：收录 ${log.article_count} 篇文献`, "success");
      loadLogs();
      openPreviewModal(log);
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "立即试发一封（预览效果）";
    }
  });

  // Subscriptions Management
  async function loadSubscriptions() {
    const email = $("sub-filter-email").value.trim();
    const qs = new URLSearchParams();
    if (email) {
      qs.set("email", email);
      qs.set("scope", "mine");
    } else {
      qs.set("scope", "all");
    }
    try {
      const items = await api(`/api/subscriptions?${qs.toString()}`);
      const activeCount = items.filter((i) => i.status === "active").length;
      $("badge-subs").textContent = activeCount;
      renderSubscriptions(items);
    } catch (err) {
      $("subscriptions-list").innerHTML = `<div class="empty-state"><div class="empty-title">${escapeHtml(err.message)}</div></div>`;
    }
  }

  function statusLabel(st) {
    const map = {
      active: "运行中",
      paused: "已暂停",
      completed: "已完成",
      missed: "已过期",
      sent: "发送成功",
      simulated: "模拟成功",
      skipped: "无新文献跳过",
      failed: "发送失败",
    };
    return map[st] || st;
  }

  function renderSubscriptions(items) {
    const box = $("subscriptions-list");
    if (!items.length) {
      box.innerHTML = `
        <div class="empty-state" style="grid-column:1/-1;">
          <div class="empty-icon">🗓️</div>
          <div class="empty-title">暂无定时订阅</div>
          <div class="empty-sub">在左侧配置关键词、频率和邮箱后即可创建</div>
        </div>`;
      return;
    }

    box.innerHTML = items
      .map(
        (sub) => `
      <div class="sub-card">
        <div class="sub-card-top">
          <div class="sub-name">${escapeHtml(sub.name)}</div>
          <span class="status-pill st-${escapeHtml(sub.status)}">${statusLabel(sub.status)}</span>
        </div>
        <div class="sub-info-list">
          <div><strong>检索式：</strong><code>${escapeHtml(sub.effective_query)}</code></div>
          <div><strong>收件人：</strong>${escapeHtml(sub.recipients.join(", "))}</div>
          <div><strong>推送周期：</strong>${escapeHtml(sub.schedule_display)}</div>
          <div><strong>下次执行：</strong>${sub.next_run_at ? escapeHtml(sub.next_run_at.replace("T", " ").slice(0, 19)) : "—"}</div>
          <div><strong>已去重文献：</strong>${sub.sent_pmid_count} 篇 · <strong>上次状态：</strong>${sub.last_status ? statusLabel(sub.last_status) : "尚未执行"}</div>
          ${sub.last_error ? `<div class="log-error">最近错误：${escapeHtml(sub.last_error)}</div>` : ""}
        </div>
        <div class="sub-actions">
          <button type="button" class="btn btn-primary btn-sm" data-act="run" data-id="${sub.id}">立即推送一次</button>
          ${
            sub.status === "active"
              ? `<button type="button" class="btn btn-outline btn-sm" data-act="pause" data-id="${sub.id}">暂停</button>`
              : sub.status === "paused"
              ? `<button type="button" class="btn btn-outline btn-sm" data-act="resume" data-id="${sub.id}">恢复</button>`
              : ""
          }
          <button type="button" class="btn btn-outline btn-sm" data-act="reset" data-id="${sub.id}">清空去重</button>
          <button type="button" class="btn btn-danger-outline btn-sm" data-act="delete" data-id="${sub.id}">删除</button>
        </div>
      </div>
    `
      )
      .join("");

    box.querySelectorAll("[data-act]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.id;
        const act = btn.dataset.act;
        try {
          if (act === "run") {
            btn.disabled = true;
            btn.textContent = "执行中...";
            const log = await api(`/api/subscriptions/${id}/run-now`, { method: "POST" });
            showToast(`执行完成：${statusLabel(log.status)}（${log.article_count} 篇）`, "success");
            loadLogs();
          } else if (act === "pause") {
            await api(`/api/subscriptions/${id}/pause`, { method: "POST" });
            showToast("已暂停订阅");
          } else if (act === "resume") {
            await api(`/api/subscriptions/${id}/resume`, { method: "POST" });
            showToast("已恢复订阅", "success");
          } else if (act === "reset") {
            await api(`/api/subscriptions/${id}/reset-dedupe`, { method: "POST" });
            showToast("已清空该订阅的去重历史", "success");
          } else if (act === "delete") {
            await api(`/api/subscriptions/${id}`, { method: "DELETE" });
            showToast("已删除订阅");
          }
          loadSubscriptions();
        } catch (err) {
          showToast(err.message, "error");
          loadSubscriptions();
        }
      });
    });
  }

  $("btn-filter-subs").addEventListener("click", loadSubscriptions);
  $("btn-show-all-subs").addEventListener("click", () => {
    $("sub-filter-email").value = "";
    loadSubscriptions();
  });
  $("btn-admin-unlock").addEventListener("click", () => {
    const pwd = window.prompt("请输入管理员密码（ADMIN_PASSWORD）以查看全部订阅：");
    if (pwd && pwd.trim()) {
      sessionStorage.setItem("pubmed_admin_pass", pwd.trim());
      $("sub-filter-email").value = "";
      loadSubscriptions();
    }
  });

  // Logs
  async function loadLogs() {
    const email = $("log-filter-email").value.trim();
    const qs = new URLSearchParams({ limit: "60" });
    if (email) qs.set("email", email);
    try {
      const logs = await api(`/api/logs?${qs.toString()}`);
      state.logsCache = logs;
      $("badge-logs").textContent = logs.length;
      renderLogs(logs);
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function deliveryModeLabel(mode) {
    const m = {
      brevo: "Brevo HTTPS",
      resend: "Resend HTTPS",
      smtp: "真实 SMTP",
      mock: "模拟发信",
    };
    return m[mode] || mode;
  }

  function renderLogs(logs) {
    const box = $("logs-list");
    if (!logs.length) {
      box.innerHTML = `<div class="empty-state"><div class="empty-icon">📬</div><div class="empty-title">暂无推送记录</div></div>`;
      return;
    }
    box.innerHTML = logs
      .map(
        (log, idx) => `
      <div class="log-row">
        <div class="log-main">
          <div class="log-title">${escapeHtml(log.subject)}</div>
          <div class="log-meta">
            <span>${deliveryModeLabel(log.delivery_mode)}</span> ·
            <span>收件人：${escapeHtml(log.recipients.join(", "))}</span> ·
            <span>文献：${log.article_count} 篇</span> ·
            <span>${escapeHtml(log.created_at.replace("T", " ").slice(0, 19))}</span>
          </div>
          ${log.error_message ? `<div class="log-error">${escapeHtml(log.error_message)}</div>` : ""}
        </div>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <span class="status-pill st-${escapeHtml(log.status)}">${statusLabel(log.status)}</span>
          ${log.has_attachment ? `<a class="btn btn-outline btn-sm" href="/api/logs/${encodeURIComponent(log.id)}/docx" target="_blank" rel="noopener">下载 Word 总结</a>` : ""}
          <button type="button" class="btn btn-outline btn-sm" data-preview-idx="${idx}">预览邮件</button>
        </div>
      </div>
    `
      )
      .join("");

    box.querySelectorAll("[data-preview-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        openPreviewModal(state.logsCache[Number(btn.dataset.previewIdx)]);
      });
    });
  }

  function openPreviewModal(log) {
    $("preview-modal-title").textContent = log.subject;
    $("preview-modal-sub").textContent = `收件人：${log.recipients.join(", ")} · 共 ${log.article_count} 篇文献`;
    $("preview-iframe").srcdoc = log.html_preview;
    $("preview-modal").classList.remove("hidden");
  }

  $("btn-refresh-logs").addEventListener("click", loadLogs);
  $("btn-clear-logs").addEventListener("click", async () => {
    try {
      await api("/api/logs", { method: "DELETE" });
      showToast("已清空推送记录");
      loadLogs();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Settings Modal
  function applyPreset(provider) {
    document.querySelectorAll(".preset-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.provider === provider);
    });
    const p = state.presets[provider];
    if (!p) return;
    $("preset-tip").textContent = p.tip;
    if (provider !== "custom") {
      $("set-smtp-host").value = p.smtp_host;
      $("set-smtp-port").value = p.smtp_port;
      $("set-smtp-ssl").checked = p.smtp_ssl;
      $("set-smtp-starttls").checked = p.smtp_starttls;
    }
  }

  document.querySelectorAll(".preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => applyPreset(btn.dataset.provider));
  });

  function toggleChannelFields(channel) {
    $("brevo-fields").classList.toggle("hidden", channel !== "brevo");
    $("resend-fields").classList.toggle("hidden", channel !== "resend");
    $("smtp-fields").classList.toggle("hidden", channel !== "smtp");
  }

  document.querySelectorAll('input[name="delivery-channel"]').forEach((radio) => {
    radio.addEventListener("change", () => toggleChannelFields(radio.value));
  });

  function updateModeBanner(cfg) {
    const ch = cfg.delivery_channel || (cfg.use_real_smtp ? "smtp" : "mock");
    const isReal = ch !== "mock";
    $("mode-dot").classList.toggle("real", isReal);
    const senderDisplay = cfg.sender_email || cfg.smtp_username || "已启用";
    const labels = {
      brevo: `Brevo HTTPS · ${senderDisplay}`,
      resend: `Resend HTTPS · ${senderDisplay}`,
      smtp: `真实 SMTP · ${senderDisplay}`,
      mock: "模拟发信模式（点击配置）",
    };
    $("mode-label").textContent = labels[ch] || labels.mock;

    const notice = $("channel-notice");
    notice.classList.toggle("real", isReal);
    if (ch === "brevo") {
      notice.textContent = `将通过 Brevo HTTPS API (${senderDisplay}) 自动向收件人发送真实邮件。`;
    } else if (ch === "resend") {
      notice.textContent = `将通过 Resend HTTPS API (${senderDisplay}) 自动向收件人发送真实邮件。`;
    } else if (ch === "smtp") {
      notice.textContent = `将通过真实 SMTP (${cfg.smtp_host}) 自动向收件人发送邮件。`;
    } else {
      notice.textContent = "当前为模拟发信模式，邮件将生成并保存至「推送记录」供在线预览。";
    }
  }

  async function loadSettings() {
    const [presets, cfg, health] = await Promise.all([
      api("/api/presets"),
      api("/api/settings"),
      api("/api/health").catch(() => ({})),
    ]);
    state.presets = presets;
    state.settings = cfg;
    state.adminProtected = cfg.admin_protected;
    $("btn-admin-unlock").classList.toggle("hidden", !cfg.admin_protected);
    if (health.timezone) {
      $("tz-badge").textContent = `(时区: ${health.timezone})`;
    }
    updateModeBanner(cfg);
  }

  function openSettingsModal() {
    const cfg = state.settings;
    if (!cfg) return;
    $("admin-pass-box").classList.toggle("hidden", !cfg.admin_protected);
    const ch = cfg.delivery_channel || (cfg.use_real_smtp ? "smtp" : "mock");
    const radio = $(`radio-ch-${ch}`);
    if (radio) radio.checked = true;
    toggleChannelFields(ch);
    applyPreset(cfg.provider || "qq");
    $("set-smtp-host").value = cfg.smtp_host || "";
    $("set-smtp-port").value = cfg.smtp_port || 465;
    $("set-smtp-ssl").checked = Boolean(cfg.smtp_ssl);
    $("set-smtp-starttls").checked = Boolean(cfg.smtp_starttls);
    $("set-smtp-user").value = cfg.smtp_username || "";
    $("set-smtp-pass").value = "";
    $("smtp-pwd-status").textContent = cfg.has_smtp_password ? "（已保存）" : "";
    $("set-brevo-key").value = "";
    $("brevo-key-status").textContent = cfg.has_brevo_api_key ? "（已保存）" : "";
    $("set-resend-key").value = "";
    $("resend-key-status").textContent = cfg.has_resend_api_key ? "（已保存）" : "";
    $("set-sender-name").value = cfg.sender_name || "PubMed 文献速递";
    $("set-sender-email").value = cfg.sender_email || "";
    $("set-ncbi-key").value = "";
    $("ncbi-key-status").textContent = cfg.has_ncbi_api_key ? "（已保存）" : "";
    $("set-ncbi-email").value = cfg.ncbi_email || "";
    $("set-base-url").value = cfg.public_base_url || window.location.origin;
    $("set-llm-base-url").value = cfg.llm_base_url || "https://api.deepseek.com/v1";
    $("set-llm-model").value = cfg.llm_model || "deepseek-chat";
    $("set-llm-key").value = "";
    $("llm-key-status").textContent = cfg.has_llm_api_key ? "（已保存）" : "";
    $("settings-modal").classList.remove("hidden");
  }

  function collectSettingsPayload() {
    const activePreset = document.querySelector(".preset-btn.active")?.dataset.provider || "custom";
    const adminPass = $("set-admin-pass").value.trim();
    if (adminPass) sessionStorage.setItem("pubmed_admin_pass", adminPass);
    const channel = document.querySelector('input[name="delivery-channel"]:checked')?.value || "mock";

    return {
      delivery_channel: channel,
      use_real_smtp: channel === "smtp",
      provider: activePreset,
      smtp_host: $("set-smtp-host").value.trim(),
      smtp_port: Number($("set-smtp-port").value || 465),
      smtp_ssl: $("set-smtp-ssl").checked,
      smtp_starttls: $("set-smtp-starttls").checked,
      smtp_username: $("set-smtp-user").value.trim(),
      smtp_password: $("set-smtp-pass").value || null,
      brevo_api_key: $("set-brevo-key").value.trim() || null,
      resend_api_key: $("set-resend-key").value.trim() || null,
      sender_name: $("set-sender-name").value.trim() || "PubMed 文献速递",
      sender_email: $("set-sender-email").value.trim(),
      ncbi_api_key: $("set-ncbi-key").value.trim() || null,
      ncbi_email: $("set-ncbi-email").value.trim(),
      public_base_url: $("set-base-url").value.trim(),
      llm_base_url: $("set-llm-base-url").value.trim() || "https://api.deepseek.com/v1",
      llm_model: $("set-llm-model").value.trim() || "deepseek-chat",
      llm_api_key: $("set-llm-key").value.trim() || null,
    };
  }

  $("btn-open-settings").addEventListener("click", openSettingsModal);
  $("btn-settings-icon").addEventListener("click", openSettingsModal);

  $("btn-test-smtp").addEventListener("click", async () => {
    const btn = $("btn-test-smtp");
    btn.disabled = true;
    btn.textContent = "测试中...";
    try {
      const res = await api("/api/settings/test-smtp", {
        method: "POST",
        body: JSON.stringify(collectSettingsPayload()),
      });
      showToast(res.message, res.ok ? "success" : "error");
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "测试 SMTP 连接";
    }
  });

  $("btn-save-settings").addEventListener("click", async () => {
    try {
      const saved = await api("/api/settings", {
        method: "PUT",
        body: JSON.stringify(collectSettingsPayload()),
      });
      state.settings = saved;
      updateModeBanner(saved);
      $("settings-modal").classList.add("hidden");
      showToast("设置已保存", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.querySelectorAll("[data-close]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $(btn.dataset.close).classList.add("hidden");
    });
  });

  // Periodic refresh for active subscriptions tab
  setInterval(() => {
    if ($("tab-subscriptions").classList.contains("active")) {
      loadSubscriptions();
    }
  }, 15000);

  // Init
  initDefaultOnceTime();
  loadSettings();
  loadSubscriptions();
  loadLogs();
})();
