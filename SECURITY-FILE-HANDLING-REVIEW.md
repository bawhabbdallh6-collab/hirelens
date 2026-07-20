# Security File-Handling Review

Date: 2026-07-20. Two upload paths: **(A) CV** (PDF/DOCX — manual upload + Gmail worker) and
**(B) Company CR document** (PDF/JPG/PNG — authenticated Edge upload).

## Defense-in-depth matrix (after this audit's fixes)

| Control | CV path | CR path |
|---|---|---|
| Extension allowlist | ✅ `.pdf/.docx` | ✅ `.pdf/.jpg/.png` (jpeg→jpg) |
| Reject client Content-Type as authority | ✅ (magic decides) | ✅ MIME **must equal** expected |
| Magic-byte check | ✅ `%PDF` / `PK` | ✅ per-type prefix |
| MIME ↔ ext ↔ magic agreement | ✅ | ✅ |
| Double-extension handled | ✅ last-ext + magic | ✅ |
| Null byte / path separators / traversal in name | ✅ rejected | n/a (name not used) |
| Server-generated object key (not original name) | ✅ `{org}/{cand}/{hash}_…` | ✅ hash-derived UUID path |
| Size cap (min>0, max) | ✅ 15 MB | ✅ 10 MB + 15 MiB body cap |
| **DOCX archive-bomb guard** | ✅ **HL-SEC-001 fix** (bounded read: 512 entries, 100 MB/entry, 200 MB total, zip-slip names) | n/a (no zip) |
| **PDF render-area/page bomb guard** | ✅ **HL-SEC-002 fix** (40 MP/page, 300-page cap) | n/a (not rendered) |
| XXE / entity expansion | ✅ python-docx `resolve_entities=False`; PyMuPDF executes no JS/actions | n/a |
| Private bucket, no public URL | ✅ signed URLs, org-verified, short TTL | ✅ private |
| AuthZ before store | ✅ role/tenant in Python + RLS | ✅ AAL2 + owner/admin + org active + active subscription (Edge) |
| Overwrite protection | ✅ | ✅ `upsert:false` |
| SHA-256 / dedup | ✅ | ✅ (client-claimed hash must match server hash) |
| Rate limit | worker-paced | ✅ `consumeRateLimit(5/hour)` |
| Excel export formula-injection neutralization | ✅ **HL-SEC-003 fix** (`= + - @` + tab/CR/LF) | — |

## Notes & residuals
- **CV DOCX bomb (HL-SEC-001)** was the one attacker-reachable, unauthenticated (via email)
  weakness; now closed at both the gate (`validate_resume_file`) and the sink (`_docx_text`),
  so preview classification, the pipeline, and the Gmail worker are all covered.
- **PDF preview/OCR (HL-SEC-002):** oversized pages are *skipped* (fail-closed), extraction of
  the rest continues; `_pdf_text` hard-caps at 300 pages.
- **CR image pixel-bomb (HL-SEC-004, Accepted):** PNG/JPG are validated structurally but not
  pixel-decoded server-side. Recommended future control: a **header-only** dimension sniff
  (PNG IHDR / JPEG SOFn) in `_shared/document.ts` to reject absurd declared dimensions without
  decoding — low effort, no dependency. Current risk is mitigated by private storage +
  attachment disposition + AI byte cap.
- **Serving:** downloads must use `Content-Disposition: attachment` + `X-Content-Type-Options:
  nosniff` (Storage/reverse-proxy responsibility — see REMAINING-RISKS).

## Synthetic test fixtures (non-malicious)
`scripts/test_security_file_handling.py` builds all fixtures in memory: a valid tiny DOCX; a
high-ratio zip entry checked against a *lowered* cap (never allocates large memory); zip-slip
entry names; a non-zip `.docx`; double-extension / magic-mismatch / traversal / null-byte /
empty / oversize CV files; a real multi-page and a 30000×30000-pt PDF (guarded *before* any
rasterization); and formula-injection strings incl. leading tab/CR/LF. **No malware, no
executable payloads, no network.**
