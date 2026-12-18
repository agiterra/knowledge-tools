import { describe, expect, test } from "bun:test";
import { chmodSync, mkdtempSync, mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

// mlpython.ensure(): a python3 without the module re-runs the script under $KNOWLEDGE_PYTHON when that one has it
// (2026-12-17: Homebrew python3 first on a codex seat's PATH lacked sentence_transformers). Hermetic: the "good"
// interpreter is a wrapper that adds a dir holding a stub module to PYTHONPATH; the running python3 cannot see it.
const SCRIPTS = join(import.meta.dir, "..", "scripts");

function fixture() {
  const t = mkdtempSync(join(tmpdir(), "mlpython-"));
  mkdirSync(join(t, "mods"));
  writeFileSync(join(t, "mods", "kt_stub_ml.py"), "");
  const good = join(t, "good-python");
  writeFileSync(good, `#!/bin/sh\nPYTHONPATH=${join(t, "mods")} exec python3 "$@"\n`);
  chmodSync(good, 0o755);
  const script = join(t, "probe.py");
  writeFileSync(script, `import sys\nsys.path.insert(0, ${JSON.stringify(SCRIPTS)})\nimport mlpython\nmlpython.ensure('kt_stub_ml')\nimport importlib.util\nprint('HAS' if importlib.util.find_spec('kt_stub_ml') else 'MISSING')\n`);
  return { good, script };
}

function run(script: string, env: Record<string, string>) {
  const clean = { ...process.env } as Record<string, string>;
  delete clean.PYTHONPATH; delete clean.KNOWLEDGE_MLPYTHON_REEXEC;
  const r = Bun.spawnSync(["python3", script, "arg1"], { env: { ...clean, ...env } });
  return { out: r.stdout.toString().trim(), err: r.stderr.toString() };
}

describe("mlpython.ensure", () => {
  test("missing module -> re-runs under $KNOWLEDGE_PYTHON that has it, and says so", () => {
    const { good, script } = fixture();
    const r = run(script, { KNOWLEDGE_PYTHON: good });
    expect(r.out).toBe("HAS");
    expect(r.err).toContain(`re-running under ${good}`);
  });
  test("venv KNOWLEDGE_PYTHON whose bin/python3 is a symlink to the running python3 -> still re-runs under it", () => {
    const { script } = fixture();
    const t = mkdtempSync(join(tmpdir(), "mlpython-venv-"));
    const venv = join(t, "venv");
    expect(Bun.spawnSync(["python3", "-m", "venv", "--without-pip", venv]).exitCode).toBe(0);
    const site = Bun.spawnSync([join(venv, "bin", "python3"), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"]).stdout.toString().trim();
    writeFileSync(join(site, "kt_stub_ml.py"), "");
    const vpy = join(venv, "bin", "python3");
    const r = run(script, { KNOWLEDGE_PYTHON: vpy });
    expect(r.out).toBe("HAS");
    expect(r.err).toContain(`re-running under ${vpy}`);
  });
  test("guard set -> no re-exec, the script sees the module missing (no loop)", () => {
    const { good, script } = fixture();
    expect(run(script, { KNOWLEDGE_PYTHON: good, KNOWLEDGE_MLPYTHON_REEXEC: "1" }).out).toBe("MISSING");
  });
  test("module present -> runs in place, no message", () => {
    const { good, script } = fixture();
    const r = run(script, { KNOWLEDGE_PYTHON: good, PYTHONPATH: join(good, "..", "mods") });
    expect(r.out).toBe("HAS");
    expect(r.err).not.toContain("re-running");
  });
});
