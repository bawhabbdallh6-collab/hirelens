"""عميل Gmail: سحب رسائل السير الذاتية ومرفقاتها + إدارة الـ labels + إرسال التنبيهات."""
from __future__ import annotations

import base64
from dataclasses import dataclass
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any, Callable
from uuid import UUID

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

import config

SCOPES = ["https://www.googleapis.com/auth/gmail.modify",
          "https://www.googleapis.com/auth/gmail.send"]


@dataclass(frozen=True, slots=True)
class GmailTenantContext:
    organization_id: str
    integration_id: str
    external_account_id: str | None = None
    secret_reference: str | None = None

    def __post_init__(self) -> None:
        for value in (self.organization_id, self.integration_id):
            try:
                parsed = UUID(str(value))
            except (TypeError, ValueError, AttributeError):
                raise RuntimeError("GMAIL_TENANT_MAPPING_REQUIRED") from None
            if not parsed.int:
                raise RuntimeError("GMAIL_TENANT_MAPPING_REQUIRED")


class GmailClient:
    def __init__(self, context: GmailTenantContext, *,
                 credential_loader: Callable[[str], Any] | None = None,
                 service_factory: Callable[..., Any] | None = None):
        if not isinstance(context, GmailTenantContext):
            raise RuntimeError("GMAIL_TENANT_MAPPING_REQUIRED")
        self.context = context
        self._credential_loader = credential_loader
        self._service_factory = service_factory or build
        self.service = self._authenticate()
        self._label_cache: dict[str, str] = {}
        self._verify_external_account()

    # ---------- المصادقة ----------
    def _authenticate(self):
        if self._credential_loader is not None:
            if not self.context.secret_reference:
                raise RuntimeError("GMAIL_SECRET_REFERENCE_REQUIRED")
            try:
                creds = self._credential_loader(self.context.secret_reference)
            except Exception:
                raise RuntimeError("GMAIL_SECRET_RESOLUTION_FAILED") from None
            if creds is None:
                raise RuntimeError("GMAIL_SECRET_RESOLUTION_FAILED")
            return self._service_factory("gmail", "v1", credentials=creds)

        # The legacy local token is development-only and explicitly mapped to one
        # integration. Production fails closed until the reviewed Vault adapter exists.
        if config.APP_ENV == "production" or config.GMAIL_SECRET_PROVIDER != "local_file":
            raise RuntimeError("GMAIL_ENCRYPTED_SECRET_PROVIDER_REQUIRED")
        creds = None
        token_path = Path(config.GMAIL_TOKEN_FILE)
        if token_path.exists():
            creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                if not Path(config.GMAIL_CREDENTIALS_FILE).exists():
                    raise RuntimeError(
                        f"ملف Gmail credentials غير موجود: {config.GMAIL_CREDENTIALS_FILE}\n"
                        "حمّله من Google Cloud Console (راجع SETUP-GUIDE.md الخطوة 3) "
                        "وضعه في مجلد المشروع باسم credentials.json")
                # أول تشغيل: يفتح المتصفح لموافقتك مرة واحدة
                flow = InstalledAppFlow.from_client_secrets_file(
                    config.GMAIL_CREDENTIALS_FILE, SCOPES)
                creds = flow.run_local_server(port=0)
            token_path.write_text(creds.to_json(), encoding="utf-8")
        return self._service_factory("gmail", "v1", credentials=creds)

    def _verify_external_account(self) -> None:
        expected = str(self.context.external_account_id or "").strip().lower()
        if not expected:
            if config.APP_ENV == "production":
                raise RuntimeError("GMAIL_EXTERNAL_ACCOUNT_REQUIRED")
            return
        try:
            profile = self.service.users().getProfile(userId="me").execute()
            actual = str(profile.get("emailAddress") or "").strip().lower()
        except Exception:
            raise RuntimeError("GMAIL_ACCOUNT_VERIFICATION_FAILED") from None
        if not actual or actual != expected:
            raise RuntimeError("GMAIL_ACCOUNT_MAPPING_MISMATCH")

    # ---------- Labels ----------
    def _label_id(self, name: str) -> str:
        """يرجع id الـ label — ينشئه إن لم يوجد."""
        if name in self._label_cache:
            return self._label_cache[name]
        labels = self.service.users().labels().list(userId="me").execute().get("labels", [])
        for lb in labels:
            self._label_cache[lb["name"]] = lb["id"]
        if name not in self._label_cache:
            created = self.service.users().labels().create(
                userId="me", body={"name": name}).execute()
            self._label_cache[name] = created["id"]
        return self._label_cache[name]

    def mark(self, message_id: str, label_name: str):
        """Adds one terminal label and removes the other terminal labels."""
        add = [self._label_id(label_name)]
        remove = [self._label_id(n) for n in (
            config.GMAIL_PROCESSED_LABEL,
            config.GMAIL_FAILED_LABEL,
            config.GMAIL_SKIPPED_LABEL,
        )
                  if n != label_name]
        self.service.users().messages().modify(
            userId="me", id=message_id,
            body={"addLabelIds": add, "removeLabelIds": remove}).execute()

    def mark_skipped(self, message_id: str) -> None:
        """Marks a non-CV message so later watcher cycles do not fetch it again."""
        self.mark(message_id, config.GMAIL_SKIPPED_LABEL)

    # ---------- بناء استعلام البحث حسب الوضع ----------
    def _build_query(self) -> str:
        """auto = فحص عام (GMAIL_SEARCH_QUERY) | label = تصنيف محدد (GMAIL_SOURCE_LABEL)."""
        exclude = (f"-label:{config.GMAIL_PROCESSED_LABEL} "
                   f"-label:{config.GMAIL_FAILED_LABEL} "
                   f"-label:{config.GMAIL_SKIPPED_LABEL}")
        if config.GMAIL_SCAN_MODE == "label":
            query = f"has:attachment {exclude}"
            if config.GMAIL_SOURCE_LABEL and config.GMAIL_SOURCE_LABEL != "INBOX":
                query += f" label:{config.GMAIL_SOURCE_LABEL}"
            else:
                query += " in:inbox"
        else:  # auto (الافتراضي)
            query = config.GMAIL_SEARCH_QUERY
            # أضف استثناء التصنيفات فقط إن لم يكن مذكورًا مسبقًا (تفادي التكرار)
            for label_name in (
                config.GMAIL_PROCESSED_LABEL,
                config.GMAIL_FAILED_LABEL,
                config.GMAIL_SKIPPED_LABEL,
            ):
                exclusion = f"-label:{label_name}"
                if exclusion not in query.split():
                    query += f" {exclusion}"
        return query

    # ---------- سحب الرسائل ----------
    def fetch_cv_messages(self, max_results: int | None = None) -> list[dict]:
        """يرجع الرسائل التي تحمل مرفقات (PDF/DOC/DOCX) — بلا فلترة CV ولا تنزيل بايتات.

        Gmail يرجع الأحدث أولًا. الفلترة الذكية والتنزيل يتمّان في pipeline.
        كل عنصر: {id, sender, subject, snippet, received_at_ms,
                  attachments:[{filename, attachment_id, data}]}
        """
        if max_results is None:
            max_results = config.GMAIL_MAX_MESSAGES
        query = self._build_query()
        resp = self.service.users().messages().list(
            userId="me", q=query, maxResults=max_results).execute()
        out = []
        for m in resp.get("messages", []):
            full = self.service.users().messages().get(
                userId="me", id=m["id"], format="full").execute()
            headers = {h["name"].lower(): h["value"]
                       for h in full.get("payload", {}).get("headers", [])}
            # بيانات المرفقات فقط (اسم + معرّف) — بلا تنزيل البايتات (تحسين السرعة)
            attachments = self._extract_attachment_meta(full.get("payload", {}))
            out.append({
                "id": m["id"],
                "sender": headers.get("from", ""),
                "subject": headers.get("subject", ""),
                "snippet": full.get("snippet", ""),  # نص مختصر للفلترة Rule-based
                "received_at_ms": int(full.get("internalDate", 0)),
                "attachments": attachments,
            })
        return out

    def _extract_attachment_meta(self, payload: dict) -> list[dict]:
        """يجمع بيانات مرفقات PDF/DOC/DOCX (اسم + attachment_id + data المضمّنة)
        دون استدعاء API لتنزيل البايتات — التنزيل يتم لاحقًا عند الطلب فقط."""
        found = []

        def walk(part):
            filename = part.get("filename") or ""
            body = part.get("body", {})
            if filename and Path(filename).suffix.lower() in config.ALLOWED_EXTENSIONS:
                # data المضمّنة (نادرة) تُفكّ فورًا؛ غير ذلك نحفظ attachment_id فقط
                inline = None
                if body.get("data"):
                    inline = base64.urlsafe_b64decode(body["data"])
                found.append({"filename": filename,
                              "attachment_id": body.get("attachmentId"),
                              "data": inline})
            for sub in part.get("parts", []) or []:
                walk(sub)

        walk(payload)
        return found

    def download_attachment(self, message_id: str, attachment_id: str) -> bytes:
        """يُنزّل بايتات مرفق واحد عند الطلب (بعد اجتياز فلترة CV)."""
        att = self.service.users().messages().attachments().get(
            userId="me", messageId=message_id, id=attachment_id).execute()
        return base64.urlsafe_b64decode(att["data"])

    # ---------- التنبيهات ----------
    def send_notification(self, to: str, subject: str, body: str):
        msg = MIMEText(body, "plain", "utf-8")
        msg["to"] = to
        msg["subject"] = subject
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        self.service.users().messages().send(userId="me", body={"raw": raw}).execute()
