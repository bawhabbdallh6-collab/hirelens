import { requireEnv, requireHttpsEnv } from "./config.ts";
import { deriveOnboardingToken } from "./crypto.ts";
import { SafeError } from "./errors.ts";
import { normalizeEmail } from "./validation.ts";

type ClaimedNotification = {
  id: string;
  template_code: string;
  recipient_email: string;
  delivery_data: Record<string, unknown>;
};

function safe(value: unknown, max = 300): string {
  return String(value ?? "").replace(/[\r\n]+/g, " ").trim().slice(0, max);
}

async function render(notification: ClaimedNotification): Promise<{ subject: string; text: string }> {
  // Delivery data may contain recipient PII assembled transiently by a
  // lease-bound RPC. It is never written into notification_outbox.
  const data = notification.delivery_data ?? {};
  switch (notification.template_code) {
    case "verify_owner_email": {
      const reference = safe(data.public_reference, 80);
      if (!/^[A-Za-z0-9_-]{32,64}$/.test(reference)) {
        throw new SafeError("NOTIFICATION_TEMPLATE_DATA_INVALID", 500);
      }
      const token = await deriveOnboardingToken("verify-email", reference);
      const url = new URL(requireHttpsEnv("PUBLIC_ONBOARDING_VERIFY_URL"));
      url.searchParams.set("token", token);
      return {
        subject: "تحقق من بريدك لإكمال اشتراك HireLens",
        text: `لإكمال طلب الاشتراك، افتح رابط التحقق التالي خلال المدة المحددة:\n${url.toString()}\nإذا لم تطلب ذلك فتجاهل الرسالة.`,
      };
    }
    case "customer_payment_confirmed": {
      const reference = safe(data.public_reference, 80);
      if (!/^[A-Za-z0-9_-]{32,64}$/.test(reference)) {
        throw new SafeError("NOTIFICATION_TEMPLATE_DATA_INVALID", 500);
      }
      const statusUrl = new URL(requireHttpsEnv("PUBLIC_ONBOARDING_STATUS_URL"));
      statusUrl.searchParams.set("ref", reference);
      const verificationToken = await deriveOnboardingToken("verify-email", reference);
      const statusProof = await deriveOnboardingToken("status", verificationToken);
      return {
        subject: "تم تأكيد الدفع — جارٍ تجهيز مساحة HireLens",
        text: `تم تأكيد الدفع للباقة ${safe(data.plan_name_ar, 120)}.\nتابع حالة التجهيز: ${statusUrl.toString()}\nرمز المتابعة (أدخله في الحقل الآمن ولا تشاركه): ${statusProof}\nلن نرسل لك كلمة مرور عبر البريد.`,
      };
    }
    case "customer_welcome": {
      const reference = safe(data.public_reference, 80);
      if (!/^[A-Za-z0-9_-]{32,64}$/.test(reference)) {
        throw new SafeError("NOTIFICATION_TEMPLATE_DATA_INVALID", 500);
      }
      const statusUrl = new URL(requireHttpsEnv("PUBLIC_ONBOARDING_STATUS_URL"));
      statusUrl.searchParams.set("ref", reference);
      const verificationToken = await deriveOnboardingToken("verify-email", reference);
      const statusProof = await deriveOnboardingToken("status", verificationToken);
      const connectUrl = requireHttpsEnv("CONNECT_EMAIL_RETURN_URL");
      let supportEmail: string;
      try {
        supportEmail = normalizeEmail(requireEnv("HIRELENS_SUPPORT_EMAIL"));
      } catch {
        throw new SafeError("EDGE_CONFIGURATION_INVALID", 503);
      }
      return {
        subject: "تم تأكيد اشتراكك — أهلًا بك في HireLens",
        text: [
          `تم تأكيد الدفع للباقة ${safe(data.plan_name_ar, 120)} وإنشاء مساحة العمل.`,
          "ستصلك دعوة حساب منفصلة وآمنة لتعيين كلمة المرور؛ لا نرسل كلمات مرور عبر البريد.",
          `تابع حالة التجهيز: ${statusUrl.toString()}`,
          `رمز المتابعة (أدخله في الحقل الآمن ولا تشاركه): ${statusProof}`,
          `بعد قبول الدعوة، اربط Gmail عبر OAuth من: ${connectUrl}`,
          "نستخدم تفويض OAuth فقط ولا نطلب كلمة مرور Gmail. الصلاحية المطلوبة هي gmail.modify لقراءة السير وإدارة وسوم المعالجة، ولا تشمل إرسال البريد.",
          supportEmail ? `الدعم: ${supportEmail}` : "",
        ].filter(Boolean).join("\n"),
      };
    }
    case "internal_new_paid_subscription":
      return {
        subject: `[HireLens] اشتراك جديد مدفوع — ${safe(data.legal_name_ar, 160)} — ${safe(data.plan_name_ar, 120)}`,
        text: [
          `المنشأة: ${safe(data.legal_name_ar, 160)}`,
          `السجل: ${safe(data.commercial_registration_number, 30)}`,
          `الرقم الضريبي: ${safe(data.vat_number, 30) || "—"}`,
          `الباقة: ${safe(data.plan_name_ar, 120)}`,
          `المبلغ بالهللات: ${safe(data.amount_halalas, 20)}`,
          `العملة: ${safe(data.currency, 3)}`,
          `معرف الفاتورة: ${safe(data.invoice_id, 80)}`,
          `مسؤول الحساب: ${safe(data.owner_full_name, 120)}`,
          `البريد: ${safe(data.owner_email, 254)}`,
          `الجوال: ${safe(data.owner_mobile_e164, 20)}`,
          data.integration_email
            ? `بريد الربط: ${safe(data.integration_email, 254)}`
            : "بريد الربط: يُحدد بعد OAuth",
          `حالة الربط: ${safe(data.integration_status, 30) || "pending"}`,
          `معرف المؤسسة: ${safe(data.organization_id, 40)}`,
          `وقت الدفع: ${safe(data.paid_at, 40)}`,
          `وقت إنشاء الحساب: ${safe(data.account_created_at, 40) || "—"}`,
          `وقت التفعيل: ${safe(data.activated_at, 40) || "قيد انتظار ربط البريد"}`,
          `رابط الإدارة: ${requireHttpsEnv("INTERNAL_ONBOARDING_ADMIN_URL")}`,
        ].join("\n"),
      };
    case "provisioning_failed":
      return {
        subject: "[HireLens] تعذر تجهيز اشتراك مدفوع",
        text: `رمز الخطأ الآمن: ${safe(data.error_code, 64)}\nمعرف الطلب: ${safe(data.onboarding_reference, 80)}`,
      };
    default:
      throw new SafeError("NOTIFICATION_TEMPLATE_NOT_ALLOWED", 500);
  }
}

export async function sendNotification(notification: ClaimedNotification): Promise<string | null> {
  const recipient = normalizeEmail(notification.recipient_email);
  const rendered = await render(notification);
  const endpoint = requireHttpsEnv("TRANSACTIONAL_EMAIL_API_URL");
  const payload = {
    from: requireEnv("TRANSACTIONAL_EMAIL_FROM"),
    to: [recipient],
    subject: rendered.subject,
    text: rendered.text,
  };
  let response: Response;
  try {
    response = await fetch(endpoint, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${requireEnv("TRANSACTIONAL_EMAIL_API_KEY")}`,
        "Content-Type": "application/json",
        "Idempotency-Key": notification.id,
      },
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(15_000),
    });
  } catch {
    // The provider may have accepted the POST before the connection failed.
    // Automatic retry could send a duplicate even with an unverified generic
    // Idempotency-Key contract, so the outbox must enter reconciliation.
    throw new SafeError("EMAIL_DELIVERY_OUTCOME_UNKNOWN", 503);
  }
  if (!response.ok) {
    if (response.status === 408 || response.status === 409 || response.status === 425 ||
        response.status === 429 || response.status >= 500) {
      throw new SafeError("EMAIL_DELIVERY_OUTCOME_UNKNOWN", 503);
    }
    throw new SafeError("EMAIL_SEND_FAILED", 502);
  }
  try {
    const data = await response.json() as Record<string, unknown>;
    const messageId = safe(data.id ?? data.message_id, 200);
    return messageId || null;
  } catch {
    return null;
  }
}
