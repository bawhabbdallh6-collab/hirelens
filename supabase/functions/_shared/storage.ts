import type { SupabaseClient } from "npm:@supabase/supabase-js@2.49.8";
import { onboardingStorageBucket } from "./config.ts";
import { sha256Hex } from "./crypto.ts";
import { SafeError } from "./errors.ts";

const TEMP_PATH = /^onboarding\/([0-9a-f-]{36})\/cr\/([0-9a-f-]{36})\.(pdf|jpg|png)$/;
const FINAL_PATH = /^organizations\/([0-9a-f-]{36})\/onboarding\/cr\/([0-9a-f-]{36})\.(pdf|jpg|png)$/;
const MAX_BYTES = 10 * 1024 * 1024;

function magicMatches(bytes: Uint8Array, extension: string): boolean {
  if (extension === "pdf") return new TextDecoder().decode(bytes.slice(0, 5)) === "%PDF-";
  if (extension === "png") return [137, 80, 78, 71, 13, 10, 26, 10]
    .every((value, index) => bytes[index] === value);
  return bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff;
}

export async function moveCrDocument(
  service: SupabaseClient,
  input: { onboardingId: string; organizationId: string; path?: string | null; sha256?: string | null },
): Promise<string | null> {
  if (!input.path) return null;
  const match = TEMP_PATH.exec(input.path);
  const finalMatch = FINAL_PATH.exec(input.path);
  if ((!match || match[1] !== input.onboardingId) &&
      (!finalMatch || finalMatch[1] !== input.organizationId)) {
    throw new SafeError("CR_DOCUMENT_SCOPE_INVALID", 500);
  }
  const fileId = (match ?? finalMatch)![2];
  const extension = (match ?? finalMatch)![3];
  const destination = `organizations/${input.organizationId}/onboarding/cr/${fileId}.${extension}`;
  const bucket = onboardingStorageBucket();
  const storage = service.storage.from(bucket);

  let downloaded = await storage.download(input.path);
  if (downloaded.error) {
    // A retry after a successful move verifies the trusted final object.
    downloaded = await storage.download(destination);
  }
  if (downloaded.error || !downloaded.data) throw new SafeError("CR_DOCUMENT_NOT_FOUND", 503);
  const bytes = new Uint8Array(await downloaded.data.arrayBuffer());
  if (bytes.length === 0 || bytes.length > MAX_BYTES || !magicMatches(bytes, extension)) {
    throw new SafeError("CR_DOCUMENT_VALIDATION_FAILED", 400);
  }
  const digest = await sha256Hex(bytes);
  if (!input.sha256 || digest !== input.sha256) throw new SafeError("CR_DOCUMENT_HASH_MISMATCH", 400);
  if (input.path !== destination) {
    const moved = await storage.move(input.path, destination);
    if (moved.error) {
      const existing = await storage.download(destination);
      if (existing.error || !existing.data ||
          await sha256Hex(new Uint8Array(await existing.data.arrayBuffer())) !== digest) {
        throw new SafeError("CR_DOCUMENT_MOVE_FAILED", 503);
      }
    }
  }
  return destination;
}
