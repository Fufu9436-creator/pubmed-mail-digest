from __future__ import annotations

import os
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

SAMPLE_PUBMED_XML = """<?xml version="1.0" encoding="UTF-8"?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation Status="Publisher">
      <PMID Version="1">40000001</PMID>
      <Article>
        <Journal>
          <JournalIssue>
            <PubDate><Year>2026</Year><Month>Dec</Month><Day>20</Day></PubDate>
          </JournalIssue>
          <Title>Journal of Respiratory Care</Title>
        </Journal>
        <ArticleTitle>Large language models for mechanical ventilation weaning &lt;test&gt;.</ArticleTitle>
        <Abstract>
          <AbstractText Label="BACKGROUND">Weaning from mechanical ventilation is critical.</AbstractText>
          <AbstractText Label="RESULTS">The LLM model achieved AUROC 0.94.</AbstractText>
        </Abstract>
        <AuthorList>
          <Author><LastName>Zhang</LastName><ForeName>Wei</ForeName></Author>
          <Author><LastName>Chen</LastName><ForeName>Lin</ForeName></Author>
        </AuthorList>
      </Article>
    </MedlineCitation>
    <PubmedData>
      <ArticleIdList>
        <ArticleId IdType="pubmed">40000001</ArticleId>
        <ArticleId IdType="doi">10.1000/jrc.2026.001</ArticleId>
      </ArticleIdList>
    </PubmedData>
  </PubmedArticle>
  <PubmedArticle>
    <MedlineCitation Status="MEDLINE">
      <PMID Version="1">40000002</PMID>
      <Article>
        <Journal>
          <JournalIssue>
            <PubDate><MedlineDate>2026 Nov-Dec</MedlineDate></PubDate>
          </JournalIssue>
          <ISOAbbreviation>Crit Care Med</ISOAbbreviation>
        </Journal>
        <ArticleTitle>ARDS biomarker discovery without abstract.</ArticleTitle>
        <ELocationID EIdType="doi">10.1000/ccm.2026.002</ELocationID>
        <AuthorList>
          <Author><CollectiveName>ARDS Consortium</CollectiveName></Author>
        </AuthorList>
      </Article>
    </MedlineCitation>
  </PubmedArticle>
</PubmedArticleSet>
"""


@pytest.fixture()
def client(tmp_path):
    db_file = tmp_path / "test_pubmed.db"
    os.environ["APP_DB_PATH"] = str(db_file)
    os.environ.pop("ADMIN_PASSWORD", None)

    from app.main import app

    with TestClient(app) as c:
        yield c

    os.environ.pop("APP_DB_PATH", None)


def _mock_search_and_fetch(req, ncbi_api_key="", ncbi_email="", exclude_pmids=None):
    from app.pubmed_service import build_pubmed_query, parse_pubmed_xml
    from app.models import PubMedSearchResponse

    all_articles, _ = parse_pubmed_xml(SAMPLE_PUBMED_XML)
    if exclude_pmids:
        filtered = [a for a in all_articles if a.pmid not in exclude_pmids]
    else:
        filtered = all_articles
    filtered = filtered[: req.max_results]
    return PubMedSearchResponse(
        effective_query=build_pubmed_query(req.keywords, req.operator, req.field, req.raw_query),
        total_count=len(all_articles),
        returned_count=len(filtered),
        articles=filtered,
    )


def test_parse_pubmed_xml_and_query_builder():
    from app.pubmed_service import build_pubmed_query, parse_pubmed_xml

    q1 = build_pubmed_query(["respiratory therapy", "LLM"], operator="AND", field="tiab")
    assert q1 == '"respiratory therapy"[tiab] AND LLM[tiab]'

    q2 = build_pubmed_query([], raw_query="CRISPR[tiab] AND Clinical Trial[pt]")
    assert q2 == "CRISPR[tiab] AND Clinical Trial[pt]"

    articles, _ = parse_pubmed_xml(SAMPLE_PUBMED_XML)
    assert len(articles) == 2
    assert articles[0].pmid == "40000001"
    assert articles[0].doi == "10.1000/jrc.2026.001"
    assert articles[0].doi_url == "https://doi.org/10.1000/jrc.2026.001"
    assert "BACKGROUND: Weaning" in articles[0].abstract
    assert articles[1].doi == "10.1000/ccm.2026.002"
    assert articles[1].authors == ["ARDS Consortium"]
    assert "未提供摘要" in articles[1].abstract


def test_html_digest_escapes_xss():
    from app.mail_service import build_pubmed_digest_email
    from app.models import PubMedArticle

    art = PubMedArticle(
        pmid="999",
        title='<script>alert("xss")</script>Study',
        authors=["Alice"],
        journal="Test J",
        pub_date="2026",
        doi="10.1000/test",
        doi_url="https://doi.org/10.1000/test",
        pubmed_url="https://pubmed.ncbi.nlm.nih.gov/999/",
        abstract="Summary <img src=x onerror=alert(1)>",
    )
    html_body, _ = build_pubmed_digest_email(
        subject="Digest <script>",
        effective_query="test[tiab]",
        articles=[art],
        custom_note="<b>note</b>",
        unsubscribe_url="http://127.0.0.1:8000/unsubscribe/abc",
    )
    assert "<script>" not in html_body
    assert "&lt;script&gt;" in html_body
    assert "10.1000/test" in html_body
    assert "unsubscribe/abc" in html_body


def test_index_health_and_settings(client):
    r_index = client.get("/")
    assert r_index.status_code == 200
    assert "PubMedPulse" in r_index.text

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r_presets = client.get("/api/presets")
    assert r_presets.status_code == 200
    assert set(r_presets.json().keys()) == {"qq", "163", "gmail", "outlook", "custom"}

    # Save password and verify it is masked and preserved on blank update
    r_put = client.put(
        "/api/settings",
        json={
            "use_real_smtp": False,
            "provider": "qq",
            "smtp_host": "smtp.qq.com",
            "smtp_port": 465,
            "smtp_ssl": True,
            "smtp_starttls": False,
            "smtp_username": "bot@qq.com",
            "smtp_password": "secret-auth-code",
            "sender_name": "PubMed Bot",
            "sender_email": "bot@qq.com",
        },
    )
    assert r_put.status_code == 200
    data = r_put.json()
    assert "smtp_password" not in data
    assert data["has_smtp_password"] is True

    r_put2 = client.put(
        "/api/settings",
        json={
            "use_real_smtp": False,
            "provider": "qq",
            "smtp_host": "smtp.qq.com",
            "smtp_port": 465,
            "smtp_ssl": True,
            "smtp_starttls": False,
            "smtp_username": "bot@qq.com",
            "smtp_password": None,
            "sender_name": "PubMed Bot Updated",
            "sender_email": "bot@qq.com",
        },
    )
    assert r_put2.status_code == 200
    assert r_put2.json()["has_smtp_password"] is True


def test_pubmed_search_and_send_test(client):
    with patch("app.main.search_and_fetch_pubmed", side_effect=_mock_search_and_fetch):
        r_search = client.post(
            "/api/pubmed/search",
            json={"keywords": ["mechanical ventilation", "LLM"], "days_back": 30, "max_results": 5},
        )
        assert r_search.status_code == 200
        res = r_search.json()
        assert res["returned_count"] == 2
        assert res["articles"][0]["doi"] == "10.1000/jrc.2026.001"

        r_bad = client.post(
            "/api/pubmed/send-test",
            json={"keywords": ["LLM"], "recipients": ["not-an-email"]},
        )
        assert r_bad.status_code == 422

        r_send = client.post(
            "/api/pubmed/send-test",
            json={
                "keywords": ["LLM"],
                "recipients": ["alice@example.com, bob@example.com"],
                "custom_note": "测试备注",
            },
        )
        assert r_send.status_code == 200
        log = r_send.json()
        assert log["status"] == "simulated"
        assert log["article_count"] == 2
        assert log["recipients"] == ["alice@example.com", "bob@example.com"]
        assert "10.1000/jrc.2026.001" in log["html_preview"]


def test_subscriptions_lifecycle_and_dedupe(client):
    future_dt = (datetime.now().astimezone() + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")

    # Daily
    r_daily = client.post(
        "/api/subscriptions",
        json={
            "keywords": ["ARDS"],
            "recipients": ["user1@example.com"],
            "schedule_type": "daily",
            "time_of_day": "08:30",
        },
    )
    assert r_daily.status_code == 200
    assert r_daily.json()["schedule_display"] == "每天 08:30"
    assert r_daily.json()["next_run_at"] is not None

    # Weekly
    r_weekly = client.post(
        "/api/subscriptions",
        json={
            "keywords": ["CRISPR"],
            "recipients": ["user2@example.com"],
            "schedule_type": "weekly",
            "days_of_week": ["mon", "fri"],
            "time_of_day": "09:00",
        },
    )
    assert r_weekly.status_code == 200
    assert r_weekly.json()["schedule_display"] == "每周 一、五 09:00"

    # Monthly (day 15 and last)
    r_monthly = client.post(
        "/api/subscriptions",
        json={
            "keywords": ["LLM"],
            "recipients": ["user1@example.com"],
            "schedule_type": "monthly",
            "day_of_month": "last",
            "time_of_day": "10:00",
        },
    )
    assert r_monthly.status_code == 200
    assert r_monthly.json()["schedule_display"] == "每月 月末最后一天 10:00"

    # Once
    r_once = client.post(
        "/api/subscriptions",
        json={
            "keywords": ["Sepsis"],
            "recipients": ["user1@example.com"],
            "schedule_type": "once",
            "run_at": future_dt,
        },
    )
    assert r_once.status_code == 200

    # Validation failures
    past_dt = (datetime.now().astimezone() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
    assert (
        client.post(
            "/api/subscriptions",
            json={
                "keywords": ["Sepsis"],
                "recipients": ["user1@example.com"],
                "schedule_type": "once",
                "run_at": past_dt,
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/subscriptions",
            json={
                "keywords": ["Sepsis"],
                "recipients": ["user1@example.com"],
                "schedule_type": "monthly",
                "day_of_month": "31",
                "time_of_day": "08:00",
            },
        ).status_code
        == 422
    )

    # Filter by email
    r_mine = client.get("/api/subscriptions", params={"email": "user2@example.com", "scope": "mine"})
    assert r_mine.status_code == 200
    assert len(r_mine.json()) == 1

    sub_id = r_daily.json()["id"]

    # Deduplication test
    with patch("app.scheduler_service.search_and_fetch_pubmed", side_effect=_mock_search_and_fetch):
        r_run1 = client.post(f"/api/subscriptions/{sub_id}/run-now")
        assert r_run1.status_code == 200
        assert r_run1.json()["status"] == "simulated"
        assert r_run1.json()["article_count"] == 2

        # Second run should skip because all PMIDs were already sent
        r_run2 = client.post(f"/api/subscriptions/{sub_id}/run-now")
        assert r_run2.status_code == 200
        assert r_run2.json()["status"] == "skipped"
        assert r_run2.json()["article_count"] == 0

        # Reset dedupe and run again
        r_reset = client.post(f"/api/subscriptions/{sub_id}/reset-dedupe")
        assert r_reset.status_code == 200
        assert r_reset.json()["sent_pmid_count"] == 0

        r_run3 = client.post(f"/api/subscriptions/{sub_id}/run-now")
        assert r_run3.status_code == 200
        assert r_run3.json()["article_count"] == 2

    # Pause, resume, unsubscribe token, delete
    assert client.post(f"/api/subscriptions/{sub_id}/pause").json()["status"] == "paused"
    assert client.post(f"/api/subscriptions/{sub_id}/resume").json()["status"] == "active"

    from app.database import get_subscription

    token = get_subscription(sub_id)["unsubscribe_token"]
    r_unsub = client.get(f"/unsubscribe/{token}")
    assert r_unsub.status_code == 200
    assert "已暂停该文献推送订阅" in r_unsub.text
    assert get_subscription(sub_id)["status"] == "paused"

    assert client.delete(f"/api/subscriptions/{sub_id}").status_code == 200


def test_health_timezone_and_idempotent_cron_tick(client):
    from zoneinfo import ZoneInfo

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    h = r_health.json()
    assert h["timezone"] == "Asia/Shanghai"
    assert h["db_backend"] == "sqlite"

    # CRON_SECRET protection
    os.environ["CRON_SECRET"] = "my-cron-secret"
    try:
        assert client.post("/api/cron/tick").status_code == 403
        assert (
            client.post("/api/cron/tick", headers={"X-Cron-Secret": "wrong"}).status_code == 403
        )
        r_ok = client.post("/api/cron/tick", headers={"X-Cron-Secret": "my-cron-secret"})
        assert r_ok.status_code == 200
        assert r_ok.json()["executed"] == 0
    finally:
        os.environ.pop("CRON_SECRET", None)

    # Create a daily subscription at 08:30 and verify idempotent catch-up via run_due_subscriptions
    r_sub = client.post(
        "/api/subscriptions",
        json={
            "keywords": ["ARDS"],
            "recipients": ["cron@example.com"],
            "schedule_type": "daily",
            "time_of_day": "08:30",
        },
    )
    assert r_sub.status_code == 200

    from app.scheduler_service import run_due_subscriptions

    tz = ZoneInfo("Asia/Shanghai")
    before_due = datetime(2026, 12, 29, 8, 15, tzinfo=tz)
    after_due = datetime(2026, 12, 29, 8, 45, tzinfo=tz)

    with patch("app.scheduler_service.search_and_fetch_pubmed", side_effect=_mock_search_and_fetch):
        res0 = run_due_subscriptions(now=before_due)
        assert res0["executed"] == 0

        res1 = run_due_subscriptions(now=after_due)
        assert res1["executed"] == 1
        assert res1["results"][0]["status"] == "simulated"

        # Calling again in the same day/slot must NOT duplicate send
        res2 = run_due_subscriptions(now=after_due)
        assert res2["executed"] == 0

        # Calling with explicit matching last_slot_key via execute_subscription also skips
        from app.scheduler_service import execute_subscription
        sub_id = r_sub.json()["id"]
        assert execute_subscription(sub_id, triggered_by="schedule", slot_key=res1["results"][0]["slot"]) is None


def test_env_settings_precedence_before_ui_save(client):
    env_keys = ["USE_REAL_SMTP", "SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD"]
    old_vals = {k: os.environ.get(k) for k in env_keys}
    try:
        os.environ["USE_REAL_SMTP"] = "true"
        os.environ["SMTP_HOST"] = "smtp.163.com"
        os.environ["SMTP_USERNAME"] = "demo@163.com"
        os.environ["SMTP_PASSWORD"] = "auth-code-123"

        r_get = client.get("/api/settings")
        assert r_get.status_code == 200
        d = r_get.json()
        assert d["use_real_smtp"] is True
        assert d["provider"] == "163"
        assert d["smtp_username"] == "demo@163.com"
        assert d["has_smtp_password"] is True

        # Once saved via UI, UI settings take precedence over env vars
        r_put = client.put(
            "/api/settings",
            json={
                "use_real_smtp": False,
                "provider": "qq",
                "smtp_host": "smtp.qq.com",
                "smtp_port": 465,
                "smtp_ssl": True,
                "smtp_starttls": False,
                "smtp_username": "ui@qq.com",
                "sender_name": "UI Sender",
                "sender_email": "ui@qq.com",
            },
        )
        assert r_put.status_code == 200
        d2 = client.get("/api/settings").json()
        assert d2["use_real_smtp"] is False
        assert d2["provider"] == "qq"
        assert d2["smtp_username"] == "ui@qq.com"
    finally:
        for k, v in old_vals.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_brevo_and_resend_https_delivery(client):
    from unittest.mock import MagicMock

    old_brevo = os.environ.get("BREVO_API_KEY")
    old_sender = os.environ.get("SENDER_EMAIL")
    try:
        os.environ["BREVO_API_KEY"] = "xkeysib-test-123"
        os.environ["SENDER_EMAIL"] = "pubmedmaildigest@163.com"

        s = client.get("/api/settings").json()
        assert s["delivery_channel"] == "brevo"
        assert s["has_brevo_api_key"] is True

        mock_get_resp = MagicMock(status_code=200)
        mock_get_resp.json.return_value = {"email": "pubmedmaildigest@163.com"}
        with patch("app.mail_service.httpx.get", return_value=mock_get_resp):
            r_test = client.post(
                "/api/settings/test-smtp",
                json={"delivery_channel": "brevo", "sender_email": "pubmedmaildigest@163.com"},
            )
            assert r_test.status_code == 200
            assert r_test.json()["ok"] is True

        mock_post_resp = MagicMock(status_code=201)
        with (
            patch("app.main.search_and_fetch_pubmed", side_effect=_mock_search_and_fetch),
            patch("app.mail_service.httpx.post", return_value=mock_post_resp) as m_post,
        ):
            r_send = client.post(
                "/api/pubmed/send-test",
                json={"keywords": ["respiratory"], "recipients": ["1441958443@qq.com"]},
            )
            assert r_send.status_code == 200
            log = r_send.json()
            assert log["delivery_mode"] == "brevo"
            assert log["status"] == "sent"
            assert m_post.call_args.args[0] == "https://api.brevo.com/v3/smtp/email"

        # Switch to Resend via UI
        client.put(
            "/api/settings",
            json={
                "delivery_channel": "resend",
                "resend_api_key": "re_test_123",
                "sender_email": "onboarding@resend.dev",
            },
        )
        with (
            patch("app.main.search_and_fetch_pubmed", side_effect=_mock_search_and_fetch),
            patch("app.mail_service.httpx.post", return_value=mock_post_resp) as m_post2,
        ):
            r_send2 = client.post(
                "/api/pubmed/send-test",
                json={"keywords": ["ARDS"], "recipients": ["1441958443@qq.com"]},
            )
            assert r_send2.status_code == 200
            assert r_send2.json()["delivery_mode"] == "resend"
            assert m_post2.call_args.args[0] == "https://api.resend.com/emails"
    finally:
        if old_brevo is None:
            os.environ.pop("BREVO_API_KEY", None)
        else:
            os.environ["BREVO_API_KEY"] = old_brevo
        if old_sender is None:
            os.environ.pop("SENDER_EMAIL", None)
        else:
            os.environ["SENDER_EMAIL"] = old_sender


def test_summarizer_docx_and_attachment_download(client):
    import io
    from unittest.mock import MagicMock
    from docx import Document
    from app.docx_service import build_summary_docx
    from app.pubmed_service import parse_pubmed_xml
    from app.summarizer_service import _polish_academic_zh, extract_structured_sections, summarize_articles

    assert _polish_academic_zh("在本研究中，我们评估了模型性能，我们的结果表明 AUROC 为 0.94。") == "该研究评估了模型性能，研究结果显示 AUROC 为 0.94。"

    articles, _ = parse_pubmed_xml(SAMPLE_PUBMED_XML)
    secs = extract_structured_sections(articles[0].abstract)
    assert [s[0] for s in secs] == ["研究背景与目的", "主要结果"]

    # Test free translation path (mocked)
    with patch("app.summarizer_service._translate_to_zh_free", return_value="大语言模型在预测机械通气撤机中的 AUROC 为 0.94。"):
        summaries = summarize_articles(articles, {})
        assert len(summaries) == 2
        assert summaries["40000001"].method == "auto_zh"
        assert "研究背景与目的：" in summaries["40000001"].zh_summary
        assert "主要结果：" in summaries["40000001"].zh_summary

    fname, docx_bytes = build_summary_docx(
        subject="呼吸支持文献总结",
        effective_query="mechanical ventilation[tiab]",
        articles=articles,
        summaries=summaries,
        custom_note="测试附言",
    )
    assert fname.endswith(".docx")
    doc = Document(io.BytesIO(docx_bytes))
    full_text = "\n".join(p.text for p in doc.paragraphs)
    assert "呼吸支持文献总结" in full_text
    assert "中文学术精要" in full_text
    assert "AUROC 为 0.94" in full_text
    assert len(doc.tables) == 1

    # Test send-test generates & stores docx attachment and exposes download endpoint
    with (
        patch("app.main.search_and_fetch_pubmed", side_effect=_mock_search_and_fetch),
        patch("app.summarizer_service._translate_to_zh_free", return_value="中文总结内容"),
    ):
        r_send = client.post(
            "/api/pubmed/send-test",
            json={
                "keywords": ["respiratory"],
                "recipients": ["1441958443@qq.com"],
                "attach_docx": True,
            },
        )
        assert r_send.status_code == 200
        log = r_send.json()
        assert log["has_attachment"] is True
        assert log["attachment_filename"].endswith(".docx")
        assert "已随邮件附带中文文献总结 Word 文档" in log["html_preview"]

        r_dl = client.get(f"/api/logs/{log['id']}/docx")
        assert r_dl.status_code == 200
        assert "wordprocessingml" in r_dl.headers["content-type"]
        dl_doc = Document(io.BytesIO(r_dl.content))
        assert len(dl_doc.tables) == 1

    # Test SMTP attachment MIME assembly
    from app.mail_service import send_email_smtp

    sent_msgs = []
    mock_smtp = MagicMock()
    mock_smtp.send_message.side_effect = lambda m: sent_msgs.append(m)
    with patch("app.mail_service._open_smtp_client", return_value=mock_smtp):
        send_email_smtp(
            cfg={"smtp_username": "a@163.com", "sender_email": "a@163.com"},
            recipients=["b@qq.com"],
            subject="With Docx",
            html_body="<p>hi</p>",
            text_body="hi",
            attachments=[{"filename": fname, "content": docx_bytes}],
        )
        assert len(sent_msgs) == 1
        atts = list(sent_msgs[0].iter_attachments())
        assert len(atts) == 1
        assert atts[0].get_filename() == fname


def test_chinese_keyword_translation_and_if_relevance_ranking():
    from app.docx_service import build_summary_docx
    from app.mail_service import build_pubmed_digest_email
    from app.models import PubMedArticle
    from app.pubmed_service import build_pubmed_query, compute_relevance_score
    from app.summarizer_service import ArticleSummary

    q_zh = build_pubmed_query(["呼吸", "机械通气"], operator="AND", field="tiab")
    assert q_zh == 'respiratory[tiab] AND "mechanical ventilation"[tiab]'

    q_legacy = build_pubmed_query([], raw_query="呼吸[tiab]")
    assert q_legacy == "respiratory[tiab]"

    relevant_art = PubMedArticle(
        pmid="1001",
        title="Mechanical ventilation weaning in acute respiratory distress syndrome",
        authors=["Smith J"],
        journal="Intensive Care Medicine",
        issn="0342-4642",
        impact_factor=7.11,
        pub_date="2026 Dec",
        pubmed_url="https://pubmed.ncbi.nlm.nih.gov/1001/",
        abstract="Mechanical ventilation and respiratory support outcomes in ICU patients.",
        mesh_terms=["Respiration, Artificial", "Respiratory Distress Syndrome"],
    )
    weak_art = PubMedArticle(
        pmid="1002",
        title="Unrelated dental implant study",
        authors=["Doe J"],
        journal="Dental J",
        issn="9999-9999",
        impact_factor=1.20,
        pub_date="2026 Dec",
        pubmed_url="https://pubmed.ncbi.nlm.nih.gov/1002/",
        abstract="Brief mention of respiratory status during anesthesia.",
        mesh_terms=["Dental Implants"],
    )

    s_rel = compute_relevance_score(relevant_art, ["respiratory", "mechanical ventilation"], 0)
    s_weak = compute_relevance_score(weak_art, ["respiratory", "mechanical ventilation"], 5)
    assert s_rel > s_weak + 30

    relevant_art.relevance_score = s_rel
    summaries = {
        "1001": ArticleSummary(pmid="1001", zh_title="机械通气撤机研究", zh_summary="研究结果：有效。", method="auto_zh")
    }
    html_body, _ = build_pubmed_digest_email("Test", q_zh, [relevant_art], summaries=summaries)
    assert "IF ≈ 7.11" in html_body
    assert f"相关度 {s_rel}%" in html_body

    _, docx_bytes = build_summary_docx("Test", q_zh, [relevant_art], summaries)
    assert len(docx_bytes) > 5000

