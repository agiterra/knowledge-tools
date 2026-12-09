import { afterAll, describe, expect, test } from "bun:test";
import { mkdtempSync, rmSync, writeFileSync, existsSync, mkdirSync } from "fs";
import { tmpdir } from "os";
import { join } from "path";

// Prose given as a shell argument is interpolated by the shell before the script sees it.
// The --stdin forms take it from a quoted heredoc instead. These tests feed text that WOULD
// execute or break quoting as an argument, and check it lands byte-for-byte.
const SCRIPTS = join(import.meta.dir, "..", "scripts");
const vault = mkdtempSync(join(tmpdir(), "kt-stdin-"));
const marker = join(vault, "PWNED");
afterAll(() => rmSync(vault, { recursive: true, force: true }));

function run(script: string, args: string[], stdin: string | null) {
  const p = Bun.spawnSync(["python3", join(SCRIPTS, script), "--vault", vault, ...args], {
    stdin: stdin === null ? "ignore" : new TextEncoder().encode(stdin),
    stdout: "pipe",
    stderr: "pipe",
  });
  return { rc: p.exitCode, out: p.stdout.toString() + p.stderr.toString() };
}

// Text a shell would run: a backtick command, $(...), and an apostrophe that ends '...'.
const hostile = `Tim's fix: \`touch ${marker}\` and $(touch ${marker}) stay text`;

describe("journal.py add --stdin", () => {
  test("summary = first line, context = the rest, stored verbatim", () => {
    expect(run("journal.py", ["init"], null).rc).toBe(0);
    const r = run("journal.py", ["add", "fact", "--stdin", "--tags", "a,b", "--source", "test"],
      `${hostile}\n\nbody line 1 \`echo hi\`\nbody line 2\n`);
    expect(r.rc).toBe(0);
    const id = r.out.match(/j:(\d+)/)?.[1];
    expect(id).toBeDefined();
    const g = run("journal.py", ["get", id!], null);
    expect(g.out).toContain(hostile);
    expect(g.out).toContain("  ---\n  body line 1 `echo hi`\n  body line 2\n");
    expect(g.out).toContain("tags: a,b");
    expect(existsSync(marker)).toBe(false);
  });
  test("empty summary is refused", () => {
    const r = run("journal.py", ["add", "fact", "--stdin"], "\nonly a body\n");
    expect(r.rc).toBe(2);
    expect(r.out).toContain("empty summary");
  });
  test("positional form still works", () => {
    const r = run("journal.py", ["add", "fact", "plain summary", "plain context"], null);
    expect(r.rc).toBe(0);
  });
});

describe("index-vault.py update --stdin", () => {
  test("summary / keywords / related lines stored verbatim", () => {
    mkdirSync(join(vault, "notes"), { recursive: true });
    const f = join(vault, "notes", "x.md");
    writeFileSync(f, "# x\n");
    const r = run("index-vault.py", ["update", f, "--stdin"], `${hostile}\nk1, k2 ,k3\nnotes/y.md\n`);
    expect(r.rc).toBe(0);
    const idx = JSON.parse(require("fs").readFileSync(join(vault, "meta", "semantic-index.json"), "utf8"));
    const entry = JSON.stringify(idx);
    expect(entry).toContain(JSON.stringify(hostile).slice(1, -1));
    expect(entry).toContain('"k2"');
    expect(entry).toContain("notes/y.md");
    expect(existsSync(marker)).toBe(false);
  });
  test("wrong line count is refused", () => {
    const f = join(vault, "notes", "x.md");
    const r = run("index-vault.py", ["update", f, "--stdin"], "only a summary\n");
    expect(r.rc).toBe(2);
    expect(r.out).toContain("expected 2-3 lines");
  });
});
