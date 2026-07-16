import { SafeError } from "./errors.ts";

export function requireEnv(name: string): string {
  const value = (Deno.env.get(name) ?? "").trim();
  if (!value) throw new SafeError("EDGE_CONFIGURATION_MISSING", 503);
  return value;
}

export function optionalEnv(name: string): string {
  return (Deno.env.get(name) ?? "").trim();
}

export function requireHttpsEnv(name: string): string {
  const value = requireEnv(name);
  let parsed: URL;
  try {
    parsed = new URL(value);
  } catch {
    throw new SafeError("EDGE_CONFIGURATION_INVALID", 503);
  }
  if (parsed.protocol !== "https:") {
    throw new SafeError("EDGE_CONFIGURATION_INVALID", 503);
  }
  return parsed.toString().replace(/\/$/, "");
}

export function envFlag(name: string, fallback = false): boolean {
  const value = optionalEnv(name).toLowerCase();
  if (!value) return fallback;
  if (value === "true") return true;
  if (value === "false") return false;
  throw new SafeError("EDGE_CONFIGURATION_INVALID", 503);
}

export function onboardingStorageBucket(): string {
  const bucket = requireEnv("ONBOARDING_STORAGE_BUCKET");
  // Migration 007 creates and locks down exactly this private bucket. Refuse
  // a typo or an alternate bucket whose public flag/policies are unknown.
  if (bucket !== "hirelens-onboarding-private") {
    throw new SafeError("EDGE_CONFIGURATION_INVALID", 503);
  }
  return bucket;
}
