import { describe, expect, test } from "bun:test";
import { mkdirSync, mkdtempSync, utimesSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

// vectorize --incremental with an EMPTY vectors.db newer than every vault file (2026-12-18 EC2: a full build died
// after creating the file) must rebuild, not say "Nothing changed". Hermetic: a stub sentence_transformers that
// raises ImportError is found by mlpython (no re-exec) and makes the build stop at get_model, after the decision.
const VECTORIZE = join(import.meta.dir, "..", "scripts", "vectorize.py");

function run(dbBytes: "empty-file" | "empty-table") {
  const t = mkdtempSync(join(tmpdir(), "vec-empty-"));
  mkdirSync(join(t, ".knowledge"));
  writeFileSync(join(t, ".knowledge", "note.md"), "# a note\nsome text\n");
  utimesSync(join(t, ".knowledge", "note.md"), new Date(1_000_000_000_000), new Date(1_000_000_000_000));
  const db = join(t, ".knowledge", "vectors.db");
  if (dbBytes === "empty-file") writeFileSync(db, "");
  else Bun.spawnSync(["sqlite3", db, "CREATE TABLE vault_vectors (path TEXT PRIMARY KEY);"]);
  mkdirSync(join(t, "stub"));
  writeFileSync(join(t, "stub", "sentence_transformers.py"), "raise ImportError('stub')\n");
  const env = { ...process.env, PYTHONPATH: join(t, "stub"), KNOWLEDGE_MLPYTHON_REEXEC: "1" } as Record<string, string>;
  const r = Bun.spawnSync(["python3", VECTORIZE, "--incremental"], { cwd: t, env });
  return r.stdout.toString() + r.stderr.toString();
}

describe("vectorize --incremental on an empty vectors.db", () => {
  test("0-byte file -> full build, not 'Nothing changed'", () => {
    const out = run("empty-file");
    expect(out).not.toContain("Nothing changed");
    expect(out).toContain("holds no vault vectors");
  });
  test("table with 0 rows -> full build, not 'Nothing changed'", () => {
    const out = run("empty-table");
    expect(out).not.toContain("Nothing changed");
    expect(out).toContain("holds no vault vectors");
  });
});
