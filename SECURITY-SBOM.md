# Security SBOM & Supply-Chain Review

Date: 2026-07-20. Local audit only — no code/deps uploaded to any cloud service.

## Runtime
- **Python 3.12.10** (supported; the app targets 3.11+). CPython from python.org.
- **Deno** (Edge Functions runtime) — version not pinned in-repo; set in Supabase platform.

## Python dependencies
- **Install target: `requirements.lock` — 103 lines, 100% pinned with `==`** (verified: no
  loose/unpinned lines). This is the artifact production must install from.
- `requirements.txt` is the **human-edited source** and uses loose `>=` pins (0 `==`). ⚠️
  **Supply-chain note:** deployment/CI must `pip install -r requirements.lock`, never the
  loose `requirements.txt`, to keep builds reproducible and avoid silent transitive drift.
- **pip-audit result: `No known vulnerabilities found`** against `requirements.lock` (PyPI
  advisory DB; only package names+versions are sent — no source leaves the machine).
- Recommendation: add hash-pinning (`--require-hashes`) and periodic scheduled `pip-audit` as
  a CI gate (no CI is present in-repo today).

## Edge (Deno) dependencies
- Single external import across all 28 Edge functions:
  **`npm:@supabase/supabase-js@2.49.8`** — pinned to an exact patch version (no `latest`, no
  mutable Git/branch URL, no unpinned `esm.sh`/`deno.land`). Good hygiene.
- No `import_map.json`/`deno.json` in-repo; the single pinned specifier is sufficient.
- ⚠️ **Verification gap:** `deno check`/`deno lint` and a Deno lockfile (`deno.lock`) could not
  be run locally (Deno not installed). Recommended before deploy: generate and commit
  `deno.lock`, run `deno check`/`deno lint` in CI. Tracked in REMAINING-RISKS.

## Install-time script / typosquat review
- No `pip install` from arbitrary URLs, no `curl | sh`, no PowerShell downloaders in tracked
  scripts (the ops `*.ps1`/`.bat` only launch local Python). Dependency names reviewed against
  their canonical PyPI packages — no typosquat indicators.

## SBOM generation
A machine SBOM (CycloneDX/SPDX) is not generated in this offline pass. Recommended:
`pip install cyclonedx-bom && cyclonedx-py requirements requirements.lock -o sbom.json` in CI.
