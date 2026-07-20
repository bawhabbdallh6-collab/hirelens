import { RPC } from "../_shared/contracts.ts";
import { requireEnv, requireHttpsEnv } from "../_shared/config.ts";
import { publicClient, rpc } from "../_shared/db.ts";
import { SafeError } from "../_shared/errors.ts";
import { assertMethod, edgeHandler, jsonResponse } from "../_shared/http.ts";

Deno.serve((request) => edgeHandler(request, async (origin) => {
  // The Streamlit public client uses one hardened POST transport for every
  // Edge call, including the read-only plan catalogue.
  assertMethod(request, "POST");
  const rows = await rpc<unknown>(publicClient(), RPC.publicPlans);
  if (!Array.isArray(rows)) throw new SafeError("PLAN_CATALOG_UNAVAILABLE", 503);
  const plans = rows.map((row) => {
    if (!row || typeof row !== "object" || Array.isArray(row)) {
      throw new SafeError("PLAN_CATALOG_UNAVAILABLE", 503);
    }
    const item = row as Record<string, unknown>;
    const price = item.price_halalas === null ? null : Number(item.price_halalas);
    if (price !== null && (!Number.isSafeInteger(price) || price <= 0)) {
      throw new SafeError("PLAN_CATALOG_UNAVAILABLE", 503);
    }
    return {
      code: String(item.code ?? "").slice(0, 40),
      name_ar: String(item.name_ar ?? "").slice(0, 120),
      name_en: String(item.name_en ?? "").slice(0, 120),
      price_halalas: price,
      currency: String(item.currency ?? "").slice(0, 3),
      billing_interval: String(item.billing_interval ?? "").slice(0, 20),
      cv_limit: item.cv_limit === null ? null : Number(item.cv_limit),
      user_limit: item.user_limit === null ? null : Number(item.user_limit),
      // Migration 009 defers an optional CR upload until after payment. It is
      // never a checkout gate, even if a legacy plan row carried the old flag.
      requires_cr_document: false,
      profile_document_optional: true,
      self_service: price !== null,
    };
  });
  const legalDocuments = {
    terms: {
      version: requireEnv("ONBOARDING_TERMS_VERSION"),
      url: requireHttpsEnv("ONBOARDING_TERMS_URL"),
    },
    privacy: {
      version: requireEnv("ONBOARDING_PRIVACY_VERSION"),
      url: requireHttpsEnv("ONBOARDING_PRIVACY_URL"),
    },
    dpa: {
      version: requireEnv("ONBOARDING_DPA_VERSION"),
      url: requireHttpsEnv("ONBOARDING_DPA_URL"),
    },
  };
  for (const document of Object.values(legalDocuments)) {
    if (!/^[A-Za-z0-9._-]{1,40}$/.test(document.version)) {
      throw new SafeError("EDGE_CONFIGURATION_INVALID", 503);
    }
  }
  return jsonResponse({ plans, legal_documents: legalDocuments }, 200, origin);
}));
