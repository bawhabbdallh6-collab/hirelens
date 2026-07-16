import {
  createClient,
  type SupabaseClient,
} from "npm:@supabase/supabase-js@2.49.8";
import { optionalEnv, requireEnv } from "./config.ts";
import { SafeError } from "./errors.ts";

const options = {
  auth: {
    persistSession: false,
    autoRefreshToken: false,
    detectSessionInUrl: false,
  },
};

export function serviceClient(): SupabaseClient {
  return createClient(
    requireEnv("SUPABASE_URL"),
    requireEnv("SUPABASE_SERVICE_ROLE_KEY"),
    options,
  );
}

export function publicClient(): SupabaseClient {
  const key = optionalEnv("SUPABASE_ANON_KEY") || optionalEnv("SUPABASE_PUBLISHABLE_KEY");
  if (!key) throw new SafeError("EDGE_CONFIGURATION_MISSING", 503);
  return createClient(requireEnv("SUPABASE_URL"), key, options);
}

export async function rpc<T = Record<string, unknown>>(
  client: SupabaseClient,
  name: string,
  args: Record<string, unknown> = {},
): Promise<T> {
  const { data, error } = await client.rpc(name, args);
  if (error) throw new SafeError("DATABASE_OPERATION_FAILED", 503);
  return data as T;
}
