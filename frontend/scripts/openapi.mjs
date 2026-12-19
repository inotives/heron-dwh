/**
 * Generates `src/shared/api/schema.d.ts` from the backend's OpenAPI schema, or
 * checks that the committed file still matches it (IP-0006, CI drift check).
 *
 *   node scripts/openapi.mjs write   # pnpm run api:generate
 *   node scripts/openapi.mjs check   # pnpm run api:check; exit 1 on drift
 *
 * The schema comes from `app.openapi()` in the backend (`uv run`), so no
 * server, database or secret is needed.
 */
import { spawnSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import openapiTS, { astToString } from "openapi-typescript";

const here = dirname(fileURLToPath(import.meta.url));
const backend = resolve(here, "../../backend");
const target = resolve(here, "../src/shared/api/schema.d.ts");
const HEADER =
  "/**\n * Generated from the backend OpenAPI schema by scripts/openapi.mjs.\n" +
  " * Do not edit: run `pnpm run api:generate`.\n */\n\n";

const mode = process.argv[2];
if (mode !== "write" && mode !== "check") {
  console.error("usage: node scripts/openapi.mjs write|check");
  process.exit(2);
}

const exported = spawnSync(
  "uv",
  [
    "run",
    "--locked",
    "--quiet",
    "python",
    "-c",
    "import json; from src.main import app; print(json.dumps(app.openapi(), sort_keys=True))",
  ],
  { cwd: backend, encoding: "utf8", maxBuffer: 32 * 1024 * 1024 },
);
if (exported.status !== 0) {
  console.error("backend OpenAPI export failed");
  console.error(exported.stderr);
  process.exit(1);
}

const ast = await openapiTS(JSON.parse(exported.stdout));
const generated = HEADER + astToString(ast);

if (mode === "write") {
  writeFileSync(target, generated);
  console.log(`wrote ${target}`);
} else {
  let committed = "";
  try {
    committed = readFileSync(target, "utf8");
  } catch {
    // missing file: drift
  }
  if (committed !== generated) {
    console.error("src/shared/api/schema.d.ts is out of date: run `pnpm run api:generate`.");
    process.exit(1);
  }
  console.log("OpenAPI types match the backend.");
}
