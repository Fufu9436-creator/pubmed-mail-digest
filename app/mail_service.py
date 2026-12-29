from __future__ import annotations

import base64
import html
import smtplib
from email.message import EmailMessage
from email.utils import formataddr
from typing import TYPE_CHECKING, Any, Optional

import httpx

from app.models import PubMedArticle
from app.timezone_utils import now_local

if TYPE_CHECKING:
    from app.summarizer_service import ArticleSummary

PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "qq": {
        "label": "QQ 邮箱",
        "smtp_host": "smtp.qq.com",
        "smtp_port": 465,
        "smtp_ssl": True,
        "smtp_starttls": False,
        "tip": "请在 QQ 邮箱「设置 → 账号 → POP3/IMAP/SMTP 服务」开启 SMTP，并使用 16 位授权码（非 QQ 密码）。",
    },
    "163": {
        "label": "163 网易邮箱",
        "smtp_host": "smtp.163.com",
        "smtp_port": 465,
        "smtp_ssl": True,
        "smtp_starttls": False,
        "tip": "请在 163 邮箱「设置 → POP3/SMTP/IMAP」开启 SMTP 服务，并填写客户端授权密码。",
    },
    "gmail": {
        "label": "Gmail",
        "smtp_host": "smtp.gmail.com",
        "smtp_port": 465,
        "smtp_ssl": True,
        "smtp_starttls": False,
        "tip": "请在 Google 账号开启两步验证后，前往「安全性 → 应用专用密码」生成 16 位专用密码。",
    },
    "outlook": {
        "label": "Outlook / Office365",
        "smtp_host": "smtp.office365.com",
        "smtp_port": 587,
        "smtp_ssl": False,
        "smtp_starttls": True,
        "tip": "Outlook SMTP 默认使用 587 端口 + STARTTLS；如开启了双重验证请使用应用密码。",
    },
    "custom": {
        "label": "自定义 SMTP",
        "smtp_host": "",
        "smtp_port": 465,
        "smtp_ssl": True,
        "smtp_starttls": False,
        "tip": "可填写企业邮箱、高校邮箱或 Resend/SendGrid/自建邮局的 SMTP 服务器信息。",
    },
}


def _friendly_smtp_error(exc: Exception) -> str:
    msg = str(exc)
    lower = msg.lower()
    if "auth" in lower or "login" in lower or "535" in lower or "password" in lower:
        return f"SMTP 认证失败（请确认使用授权码/应用专用密码，而非邮箱登录密码）: {msg}"
    if "timed out" in lower or "timeout" in lower:
        return f"连接 SMTP 服务器超时，请检查主机地址、端口或防火墙设置: {msg}"
    return msg


def _open_smtp_client(cfg: dict[str, Any]) -> smtplib.SMTP:
    host = (cfg.get("smtp_host") or "").strip()
    port = int(cfg.get("smtp_port") or 465)
    use_ssl = bool(cfg.get("smtp_ssl", True))
    use_starttls = bool(cfg.get("smtp_starttls", False))
    username = (cfg.get("smtp_username") or "").strip()
    password = cfg.get("smtp_password") or ""

    if not host or not username or not password:
        raise ValueError("SMTP 配置不完整，请先填写服务器、发件账号和授权码")

    if use_ssl:
        client: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=20)
    else:
        client = smtplib.SMTP(host, port, timeout=20)
        client.ehlo()
        if use_starttls:
            client.starttls()
            client.ehlo()

    client.login(username, password)
    return client


def test_smtp_connection(cfg: dict[str, Any]) -> tuple[bool, str]:
    try:
        client = _open_smtp_client(cfg)
        try:
            client.noop()
        finally:
            try:
                client.quit()
            except Exception:
                pass
        return True, "SMTP 服务器连接与授权验证成功！"
    except Exception as exc:
        return False, _friendly_smtp_error(exc)


def _format_authors(authors: list[str]) -> str:
    if not authors:
        return "未知作者"
    if len(authors) <= 6:
        return ", ".join(authors)
    return ", ".join(authors[:6]) + ", et al."


def build_pubmed_digest_email(
    subject: str,
    effective_query: str,
    articles: list[PubMedArticle],
    custom_note: str = "",
    unsubscribe_url: Optional[str] = None,
    summaries: Optional[dict[str, Any]] = None,
    attachment_filename: Optional[str] = None,
) -> tuple[str, str]:
    """Render an XSS-safe, scholarly HTML digest with DOI & Abstract for each PubMed article."""
    now_str = now_local().strftime("%Y-%m-%d %H:%M:%S")

    text_lines = [
        subject,
        f"PubMed 检索式: {effective_query}",
        f"本期收录文献: {len(articles)} 篇",
        f"生成时间: {now_str}",
        "",
    ]
    if custom_note.strip():
        text_lines.extend([f"备注: {custom_note.strip()}", ""])

    cards_html: list[str] = []
    if not articles:
        cards_html.append(
            '<div style="padding:22px;border:1px dashed #cbd5e1;border-radius:10px;'
            'background:#f8fafc;color:#64748b;text-align:center;font-size:14px;">'
            "本次检索在 PubMed 暂未发现新增匹配文献。"
            "</div>"
        )
        text_lines.append("本次检索在 PubMed 暂未发现新增匹配文献。")
    else:
        for idx, art in enumerate(articles, start=1):
            title_esc = html.escape(art.title)
            authors_esc = html.escape(_format_authors(art.authors))
            journal_esc = html.escape(art.journal)
            date_esc = html.escape(art.pub_date)
            pmid_esc = html.escape(art.pmid)
            pubmed_url_esc = html.escape(art.pubmed_url, quote=True)

            if art.doi and art.doi_url:
                doi_esc = html.escape(art.doi)
                doi_url_esc = html.escape(art.doi_url, quote=True)
                doi_badge = (
                    f'<a href="{doi_url_esc}" target="_blank" rel="noopener" '
                    'style="display:inline-block;padding:3px 9px;background:#ecfeff;color:#0e7490;'
                    'border:1px solid #a5f3fc;border-radius:6px;font-size:12px;font-weight:600;'
                    f'text-decoration:none;">DOI: {doi_esc}</a>'
                )
                doi_text = f"DOI: {art.doi} ({art.doi_url})"
            else:
                doi_badge = (
                    '<span style="display:inline-block;padding:3px 9px;background:#f1f5f9;color:#64748b;'
                    'border-radius:6px;font-size:12px;">暂无 DOI</span>'
                )
                doi_text = "DOI: 暂无"

            pmid_badge = (
                f'<a href="{pubmed_url_esc}" target="_blank" rel="noopener" '
                'style="display:inline-block;padding:3px 9px;background:#eff6ff;color:#1d4ed8;'
                'border:1px solid #bfdbfe;border-radius:6px;font-size:12px;font-weight:600;'
                f'text-decoration:none;margin-left:6px;">PMID: {pmid_esc}</a>'
            )

            if_badge = ""
            if art.impact_factor is not None:
                if_badge = (
                    '<span style="display:inline-block;padding:3px 9px;background:#fffbeb;color:#b45309;'
                    'border:1px solid #fde68a;border-radius:6px;font-size:12px;font-weight:600;margin-left:6px;">'
                    f'IF ≈ {art.impact_factor:.2f}</span>'
                )

            rel_badge = ""
            if art.relevance_score is not None:
                rel_badge = (
                    '<span style="display:inline-block;padding:3px 9px;background:#ecfdf5;color:#047857;'
                    'border:1px solid #a7f3d0;border-radius:6px;font-size:12px;font-weight:600;margin-left:6px;">'
                    f'相关度 {art.relevance_score}%</span>'
                )

            abs_paragraphs = []
            for para in art.abstract.split("\n\n"):
                p_esc = html.escape(para.strip())
                if ":" in p_esc[:32]:
                    head, rest = p_esc.split(":", 1)
                    if head.isupper() and len(head) <= 28:
                        p_esc = f'<strong style="color:#0f172a;">{head}:</strong>{rest}'
                abs_paragraphs.append(f'<p style="margin:0 0 8px 0;">{p_esc}</p>')
            abs_html = "".join(abs_paragraphs)

            sm = summaries.get(art.pmid) if summaries else None
            zh_summary_html = ""
            if sm:
                zh_title_esc = html.escape(sm.zh_title)
                sum_lines_html: list[str] = []
                for raw_ln in sm.zh_summary.split("\n"):
                    ln = raw_ln.strip()
                    if not ln:
                        continue
                    ln_esc = html.escape(ln)
                    for lbl in ("研究背景与目的：", "研究方法：", "主要结果：", "研究结论："):
                        if ln_esc.startswith(lbl):
                            ln_esc = f'<strong style="color:#1e40af;">{lbl}</strong>{ln_esc[len(lbl):]}'
                            break
                    sum_lines_html.append(f'<div style="margin-bottom:4px;">{ln_esc}</div>')
                zh_summary_html = (
                    '<div style="margin-bottom:10px;padding:11px 13px;background:#eff6ff;'
                    'border-left:3px solid #2563eb;border-radius:6px;font-size:13px;line-height:1.68;color:#1e293b;">'
                    f'<div style="font-weight:700;color:#1d4ed8;margin-bottom:5px;">中文学术精要 · {zh_title_esc}</div>'
                    f'{"".join(sum_lines_html)}'
                    "</div>"
                )
                text_lines.append(f"中文学术精要 ({sm.zh_title}):\n{sm.zh_summary}")

            cards_html.append(
                f"""
                <div style="margin-bottom:16px;padding:18px 20px;border:1px solid #e2e8f0;border-radius:12px;background:#ffffff;">
                  <div style="font-size:16px;font-weight:700;line-height:1.45;margin-bottom:8px;">
                    <a href="{pubmed_url_esc}" target="_blank" rel="noopener" style="color:#0f172a;text-decoration:none;">
                      {idx}. {title_esc}
                    </a>
                  </div>
                  <div style="font-size:13px;color:#475569;margin-bottom:10px;line-height:1.5;">
                    <span>{authors_esc}</span><br>
                    <span style="color:#64748b;"><em>{journal_esc}</em> &nbsp;·&nbsp; {date_esc}</span>
                  </div>
                  <div style="margin-bottom:12px;">
                    {doi_badge}
                    {pmid_badge}
                    {if_badge}
                    {rel_badge}
                  </div>
                  {zh_summary_html}
                  <div style="font-size:13.5px;line-height:1.7;color:#334155;background:#f8fafc;padding:12px 14px;border-radius:8px;border-left:3px solid #cbd5e1;">
                    <div style="font-size:11px;font-weight:700;color:#64748b;letter-spacing:0.6px;margin-bottom:6px;text-transform:uppercase;">Abstract / 摘要</div>
                    {abs_html}
                  </div>
                </div>
                """
            )

            text_lines.extend(
                [
                    f"[{idx}] {art.title}",
                    f"Authors: {_format_authors(art.authors)}",
                    f"Journal: {art.journal} | Date: {art.pub_date}",
                    f"{doi_text} | PubMed: {art.pubmed_url}",
                    f"Abstract:\n{art.abstract}",
                    "=" * 60,
                ]
            )

    note_block = ""
    if custom_note.strip():
        note_esc = html.escape(custom_note.strip()).replace("\n", "<br>")
        note_block = (
            '<div style="margin:14px 0 18px;padding:12px 16px;background:#eef2ff;'
            'border-left:4px solid #4f46e5;border-radius:6px;color:#1e293b;font-size:14px;line-height:1.6;">'
            f'<strong>订阅备注：</strong>{note_esc}</div>'
        )

    unsub_block = ""
    if unsubscribe_url:
        unsub_esc = html.escape(unsubscribe_url, quote=True)
        unsub_block = (
            f' &nbsp;·&nbsp; <a href="{unsub_esc}" style="color:#64748b;text-decoration:underline;">'
            "取消此定时订阅</a>"
        )
        text_lines.extend(["", f"如需退订请访问: {unsubscribe_url}"])

    att_banner = ""
    if attachment_filename:
        att_banner = (
            '<div style="margin:0 0 14px;padding:10px 14px;background:#ecfdf5;border:1px solid #a7f3d0;'
            'border-radius:8px;color:#065f46;font-size:13px;">'
            f'📎 已随邮件附带中文文献总结 Word 文档：<strong>{html.escape(attachment_filename)}</strong>'
            "</div>"
        )

    html_body = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>{html.escape(subject)}</title></head>
<body style="margin:0;padding:24px;background:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;">
  <div style="max-width:720px;margin:0 auto;background:#ffffff;border-radius:14px;overflow:hidden;border:1px solid #e2e8f0;">
    <div style="background:linear-gradient(135deg,#1d4ed8,#4f46e5);padding:24px 26px;color:#ffffff;">
      <div style="font-size:12px;opacity:0.88;letter-spacing:0.6px;">PubMedPulse · 文献关键词定时速递</div>
      <h1 style="margin:6px 0 0;font-size:20px;font-weight:700;line-height:1.35;">{html.escape(subject)}</h1>
    </div>
    <div style="padding:20px 26px;">
      <div style="padding:10px 14px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;font-size:13px;color:#475569;margin-bottom:16px;line-height:1.6;">
        <div><strong>检索式：</strong><code style="background:#e2e8f0;padding:2px 6px;border-radius:4px;color:#0f172a;">{html.escape(effective_query)}</code></div>
        <div><strong>本期篇数：</strong><strong style="color:#2563eb;">{len(articles)}</strong> 篇 &nbsp;·&nbsp; <strong>生成时间：</strong>{html.escape(now_str)}</div>
      </div>
      {att_banner}
      {note_block}
      {''.join(cards_html)}
    </div>
    <div style="padding:16px 26px;background:#f8fafc;border-top:1px solid #e2e8f0;font-size:12px;color:#94a3b8;text-align:center;line-height:1.6;">
      文献元数据与摘要检索自 NCBI PubMed E-utilities ·
      <a href="https://pubmed.ncbi.nlm.nih.gov/disclaimer/" target="_blank" rel="noopener" style="color:#64748b;">PubMed Disclaimer</a>
      {unsub_block}
    </div>
  </div>
</body>
</html>"""

    return html_body, "\n".join(text_lines)


def send_email_smtp(
    cfg: dict[str, Any],
    recipients: list[str],
    subject: str,
    html_body: str,
    text_body: str,
    attachments: Optional[list[dict[str, Any]]] = None,
) -> None:
    sender_email = (cfg.get("sender_email") or cfg.get("smtp_username") or "").strip()
    sender_name = (cfg.get("sender_name") or "PubMed 文献速递").strip()
    if not sender_email:
        raise ValueError("发件人邮箱不能为空，请先在「发信邮箱设置」中配置")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((sender_name, sender_email))
    msg["To"] = ", ".join(recipients)
    msg.set_content(text_body, subtype="plain", charset="utf-8")
    msg.add_alternative(html_body, subtype="html", charset="utf-8")

    for att in attachments or []:
        msg.add_attachment(
            att["content"],
            maintype="application",
            subtype="vnd.openxmlformats-officedocument.wordprocessingml.document",
            filename=att["filename"],
        )

    client = _open_smtp_client(cfg)
    try:
        client.send_message(msg)
    finally:
        try:
            client.quit()
        except Exception:
            pass


def get_effective_delivery_channel(cfg: dict[str, Any]) -> str:
    ch = (cfg.get("delivery_channel") or "").strip().lower()
    if ch in {"mock", "brevo", "resend", "smtp"}:
        return ch
    return "smtp" if cfg.get("use_real_smtp") else "mock"


def send_email_brevo(
    cfg: dict[str, Any],
    recipients: list[str],
    subject: str,
    html_body: str,
    text_body: str,
    attachments: Optional[list[dict[str, Any]]] = None,
) -> None:
    api_key = (cfg.get("brevo_api_key") or "").strip()
    if not api_key:
        raise ValueError("Brevo API Key 不能为空，请先填写 Brevo API Key")
    sender_email = (cfg.get("sender_email") or cfg.get("smtp_username") or "").strip()
    sender_name = (cfg.get("sender_name") or "PubMed 文献速递").strip()
    if not sender_email:
        raise ValueError("发件人邮箱不能为空，请填写已在 Brevo 验证的发件邮箱")

    payload: dict[str, Any] = {
        "sender": {"name": sender_name, "email": sender_email},
        "to": [{"email": r} for r in recipients],
        "subject": subject,
        "htmlContent": html_body,
        "textContent": text_body,
    }
    if attachments:
        payload["attachment"] = [
            {
                "name": att["filename"],
                "content": base64.b64encode(att["content"]).decode("ascii"),
            }
            for att in attachments
        ]

    resp = httpx.post(
        "https://api.brevo.com/v3/smtp/email",
        headers={
            "api-key": api_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=25.0,
    )
    if resp.status_code not in (200, 201, 202):
        detail = resp.text[:300]
        try:
            detail = resp.json().get("message") or detail
        except Exception:
            pass
        raise ValueError(f"Brevo 发信失败 ({resp.status_code}): {detail}")


def send_email_resend(
    cfg: dict[str, Any],
    recipients: list[str],
    subject: str,
    html_body: str,
    text_body: str,
    attachments: Optional[list[dict[str, Any]]] = None,
) -> None:
    api_key = (cfg.get("resend_api_key") or "").strip()
    if not api_key:
        raise ValueError("Resend API Key 不能为空，请先填写 Resend API Key")
    sender_email = (cfg.get("sender_email") or cfg.get("smtp_username") or "onboarding@resend.dev").strip()
    sender_name = (cfg.get("sender_name") or "PubMed 文献速递").strip()

    payload: dict[str, Any] = {
        "from": f"{sender_name} <{sender_email}>",
        "to": recipients,
        "subject": subject,
        "html": html_body,
        "text": text_body,
    }
    if attachments:
        payload["attachments"] = [
            {
                "filename": att["filename"],
                "content": base64.b64encode(att["content"]).decode("ascii"),
            }
            for att in attachments
        ]

    resp = httpx.post(
        "https://api.resend.com/emails",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=25.0,
    )
    if resp.status_code not in (200, 201, 202):
        detail = resp.text[:300]
        try:
            detail = resp.json().get("message") or detail
        except Exception:
            pass
        raise ValueError(f"Resend 发信失败 ({resp.status_code}): {detail}")


def deliver_email(
    cfg: dict[str, Any],
    recipients: list[str],
    subject: str,
    html_body: str,
    text_body: str,
    attachments: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, str]:
    channel = get_effective_delivery_channel(cfg)
    if channel == "brevo":
        send_email_brevo(cfg, recipients, subject, html_body, text_body, attachments=attachments)
        return "brevo", "sent"
    if channel == "resend":
        send_email_resend(cfg, recipients, subject, html_body, text_body, attachments=attachments)
        return "resend", "sent"
    if channel == "smtp":
        send_email_smtp(cfg, recipients, subject, html_body, text_body, attachments=attachments)
        return "smtp", "sent"
    return "mock", "simulated"


def test_mail_connection(cfg: dict[str, Any]) -> tuple[bool, str]:
    channel = get_effective_delivery_channel(cfg)
    if channel == "mock":
        return True, "当前为模拟发信模式，无需外部邮箱验证。"
    if channel == "brevo":
        api_key = (cfg.get("brevo_api_key") or "").strip()
        if not api_key:
            return False, "请先填写 Brevo API Key。"
        try:
            resp = httpx.get(
                "https://api.brevo.com/v3/account",
                headers={"api-key": api_key, "Accept": "application/json"},
                timeout=15.0,
            )
            if resp.status_code == 200:
                email_acct = resp.json().get("email") or "已验证"
                return True, f"Brevo API Key 验证成功（账号：{email_acct}）！"
            return False, f"Brevo 验证失败 ({resp.status_code}): {resp.text[:200]}"
        except Exception as exc:
            return False, f"连接 Brevo 失败: {exc}"
    if channel == "resend":
        api_key = (cfg.get("resend_api_key") or "").strip()
        if not api_key:
            return False, "请先填写 Resend API Key。"
        try:
            resp = httpx.get(
                "https://api.resend.com/domains",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=15.0,
            )
            if resp.status_code == 200:
                return True, "Resend API Key 验证成功！"
            return False, f"Resend 验证失败 ({resp.status_code}): {resp.text[:200]}"
        except Exception as exc:
            return False, f"连接 Resend 失败: {exc}"
    return test_smtp_connection(cfg)
