import { afterAll, describe, expect, test } from "bun:test";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "fs";
import { gzipSync } from "zlib";
import { tmpdir } from "os";
import { join } from "path";

// A gzip (or any non-UTF-8) file saved under a .md name must not stop scan for the whole
// vault (Vacherin 1050763: UnicodeDecodeError 0x8b at position 1). scan skips it, names it
// with the error on stderr, and still lists the readable files. file/update refuse it rc=1.
const SCRIPT = join(import.meta.dir, "..", "scripts", "index-vault.py");
const root = mkdtempSync(join(tmpdir(), "kt-nonutf8-"));
afterAll(() => rmSync(root, { recursive: true, force: true }));

const vault = join(root, "vault");
mkdirSync(join(vault, "meta"), { recursive: true });
const good = join(vault, "good.md");
const gz = join(vault, "audit", "RESULT.md");
mkdirSync(join(vault, "audit"));
writeFileSync(good, "# good\nline\n");
writeFileSync(gz, gzipSync(Buffer.from("# hidden\n")));
writeFileSync(join(vault, "meta", "semantic-index.json"), JSON.stringify({ version: 1, entries: {} }));

function run(args: string[]) {
  const p = Bun.spawnSync(["python3", SCRIPT, "--vault", vault, ...args], { cwd: root, stdout: "pipe", stderr: "pipe" });
  return { rc: p.exitCode, out: p.stdout.toString(), err: p.stderr.toString() };
}

describe("index-vault with a non-UTF-8 .md file", () => {
  test("scan skips it, names it on stderr, still lists readable files", () => {
    const r = run(["scan"]);
    expect(r.rc).toBe(0);
    expect(r.out).toContain(`NEEDS_INDEX: ${good}`);
    expect(r.out).not.toContain(`NEEDS_INDEX: ${gz}`);
    expect(r.out).toContain("1 file(s) skipped: not UTF-8 text");
    expect(r.err).toContain(`UNREADABLE: ${gz}: not UTF-8 text (gzip data): UnicodeDecodeError`);
  });

  test("file refuses it with rc=1 and a named error", () => {
    const r = run(["file", gz]);
    expect(r.rc).toBe(1);
    expect(r.err).toContain(`Error: ${gz} is not UTF-8 text`);
  });

  test("update --stdin refuses it with rc=1 and leaves the index unchanged", () => {
    const p = Bun.spawnSync(["python3", SCRIPT, "--vault", vault, "update", gz, "--stdin"],
      { cwd: root, stdin: Buffer.from("summary\nk1,k2\n"), stdout: "pipe", stderr: "pipe" });
    expect(p.exitCode).toBe(1);
    expect(p.stderr.toString()).toContain("is not UTF-8 text");
    const idx = JSON.parse(require("fs").readFileSync(join(vault, "meta", "semantic-index.json"), "utf8"));
    expect(Object.keys(idx.entries)).not.toContain(gz);
  });
});
