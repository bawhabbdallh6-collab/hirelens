import { sha256Hex } from "./crypto.ts";
import { SafeError } from "./errors.ts";

const MAX_DOCUMENT_BYTES = 10 * 1024 * 1024;
const TYPES: Record<string, { mime: string; magic: number[] }> = {
  pdf: { mime: "application/pdf", magic: [0x25, 0x50, 0x44, 0x46, 0x2d] },
  png: { mime: "image/png", magic: [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a] },
  jpg: { mime: "image/jpeg", magic: [0xff, 0xd8, 0xff] },
};

export type ValidatedDocument = {
  bytes: Uint8Array;
  extension: "pdf" | "png" | "jpg";
  mime: string;
  sha256: string;
  size: number;
};

export async function validateDocument(value: unknown): Promise<ValidatedDocument | null> {
  if (value === null || value === undefined) return null;
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new SafeError("CR_DOCUMENT_INVALID", 400);
  }
  const input = value as Record<string, unknown>;
  const fileName = String(input.file_name ?? "").trim().toLowerCase();
  let extension = fileName.includes(".") ? fileName.split(".").pop() ?? "" : "";
  if (extension === "jpeg") extension = "jpg";
  if (!(extension in TYPES)) throw new SafeError("CR_DOCUMENT_TYPE_NOT_ALLOWED", 400);
  const type = TYPES[extension];
  const mime = String(input.mime_type ?? "").trim().toLowerCase();
  if (mime !== type.mime) throw new SafeError("CR_DOCUMENT_MIME_MISMATCH", 400);
  const encoded = String(input.content_base64 ?? "").trim();
  // 10 MiB becomes at most 13,981,016 base64 characters plus padding.
  if (!encoded || encoded.length > 13_981_020 || !/^[A-Za-z0-9+/]*={0,2}$/.test(encoded)) {
    throw new SafeError("CR_DOCUMENT_TOO_LARGE", 413);
  }
  let bytes: Uint8Array;
  try {
    const binary = atob(encoded);
    bytes = Uint8Array.from(binary, (character) => character.charCodeAt(0));
  } catch {
    throw new SafeError("CR_DOCUMENT_ENCODING_INVALID", 400);
  }
  if (bytes.length === 0) throw new SafeError("CR_DOCUMENT_EMPTY", 400);
  if (bytes.length > MAX_DOCUMENT_BYTES) throw new SafeError("CR_DOCUMENT_TOO_LARGE", 413);
  if (!type.magic.every((item, index) => bytes[index] === item)) {
    throw new SafeError("CR_DOCUMENT_CONTENT_MISMATCH", 400);
  }
  const digest = await sha256Hex(bytes);
  const claimedDigest = String(input.sha256 ?? "").trim().toLowerCase();
  if (claimedDigest && claimedDigest !== digest) {
    throw new SafeError("CR_DOCUMENT_HASH_MISMATCH", 400);
  }
  return {
    bytes,
    extension: extension as "pdf" | "png" | "jpg",
    mime,
    sha256: digest,
    size: bytes.length,
  };
}
