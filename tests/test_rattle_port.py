# Copyright 2026 Zdgsd
# SPDX-License-Identifier: Apache-2.0
"""Tests for rattle-port: fixture packages in temp dirs, run end to end
through the CLI, scaffold checked file by file."""

import importlib.machinery
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "rattle-port.py"
LOADER = importlib.machinery.SourceFileLoader("rattle_port", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
rp = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(rp)


def make_pkg(root, pkg_json, files):
    """Write a fake npm package into root/package and tar it. Returns the tarball."""
    pkg_dir = root / "package"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "package.json").write_text(json.dumps(pkg_json, indent=2))
    for rel, text in files.items():
        p = pkg_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    tgz = root / "pkg.tgz"
    with tarfile.open(tgz, "w:gz") as tf:
        tf.add(pkg_dir, arcname="package")
    return tgz


JS_PKG = {
    "name": "demo",
    "version": "1.2.3",
    "main": "index.js",
    "scripts": {"test": "node test/run.js"},
    "dependencies": {"dep-a": "^1.0.0"},
}
JS_FILES = {
    "index.js": """\
'use strict'
const compare = (a, b) => a === b

function lookup (key) { return key }
exports.compare = compare
exports.lookup = lookup
exports.MAP = { get: lookup }
""",
    "test/run.js": "console.log('demo tests')\n",
}

DTS_PKG = {
    "name": "typed-demo",
    "version": "0.1.0",
    "main": "index.js",
    "types": "index.d.ts",
}
DTS_FILES = {
    "index.d.ts": """\
export declare function parse(input: string): number;
export declare class Widget {
  render(): string;
}
export declare type Config = { strict: boolean };
export declare const VERSION: string;
""",
    "index.js": "module.exports = {}\n",
}


def run_cli(*args, cache):
    env = {"RATTLE_PORT_CACHE": str(cache), "PATH": "/usr/bin:/bin:/usr/local/bin"}
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True, text=True, env=env)


class ImportTests(unittest.TestCase):
    def scaffold(self, pkg_json, files, extra_args=()):
        root = Path(tempfile.mkdtemp(prefix="rattle-port-test-"))
        cache = root / "cache"
        cache.mkdir()
        tgz = make_pkg(root, pkg_json, files)
        name = pkg_json["name"]
        import tarfile as tf
        # The CLI expects <stem>-<version>.tgz in the cache.
        stem = name.lstrip("@").replace("/", "_")
        (cache / ("%s-%s.tgz" % (stem, pkg_json["version"]))).write_bytes(tgz.read_bytes())
        out = root / "out"
        p = run_cli("import", "npm:%s" % name, "--out", str(out), "--offline",
                    *extra_args, cache=cache)
        self.assertEqual(p.returncode, 0, p.stderr)
        return out

    def test_js_package_scaffold(self):
        out = self.scaffold(JS_PKG, JS_FILES)
        for rel in ("MODULE.bazel", "BUILD.bazel", "rattle.toml", "antt-project.json",
                    "PORT.md", ".gitignore", "src/lib.rt", "specs/Lib.antt",
                    "proofs/Lib.antt"):
            self.assertTrue((out / rel).is_file(), "missing %s" % rel)
        lib = (out / "src/lib.rt").read_text()
        self.assertIn("pub fn compare()", lib)
        self.assertIn("pub fn lookup()", lib)
        # The stubs quote the upstream declaration lines.
        self.assertIn("const compare = (a, b) => a === b", lib)
        self.assertEqual(lib.count("\n    todo!()"), 2)  # the header comment also mentions todo!()
        # MAP is an object literal -> a value, not a function stub.
        self.assertIn("exports `MAP` as a value", lib)

    def test_module_bazel_and_manifest(self):
        out = self.scaffold(JS_PKG, JS_FILES)
        self.assertIn('module(name = "demo")', (out / "MODULE.bazel").read_text())
        self.assertIn('name = "demo"', (out / "BUILD.bazel").read_text())
        self.assertIn("proved = False", (out / "BUILD.bazel").read_text())
        toml = (out / "rattle.toml").read_text()
        self.assertIn('name = "demo"', toml)
        self.assertIn('version = "1.2.3"', toml)
        self.assertIn('targets = ["x86_64-linux"]', toml)

    def test_port_md_tracker(self):
        out = self.scaffold(JS_PKG, JS_FILES)
        port = (out / "PORT.md").read_text()
        self.assertIn("| `compare` | function | [x] | [x] | [ ] | [ ] |", port)
        self.assertIn("| `lookup` | function | [x] | [x] | [ ] | [ ] |", port)
        self.assertIn("| `MAP` | value | [x] | [x] | [ ] | [ ] |", port)
        # The honesty section: what the tool does not do.
        self.assertIn("Translate arbitrary JavaScript", port)
        self.assertIn("Prove f64", port)

    def test_dts_extraction(self):
        out = self.scaffold(DTS_PKG, DTS_FILES)
        lib = (out / "src/lib.rt").read_text()
        self.assertIn("pub fn parse()", lib)
        self.assertIn("parse(input: string): number", lib)  # the .d.ts signature
        self.assertIn("exports `Widget` as a class", lib)
        self.assertIn("exports `Config` as a type", lib)
        self.assertIn("exports `VERSION` as a value", lib)
        port = (out / "PORT.md").read_text()
        self.assertIn("ships .d.ts", port)

    def test_status_reads_back(self):
        out = self.scaffold(JS_PKG, JS_FILES)
        p = run_cli("status", str(out), cache=out.parent / "cache")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("`compare`", p.stdout)
        self.assertIn("3 extracted, 3 scaffolded, 0 implemented, 0 proved", p.stdout)
        self.assertIn("next: `compare` is scaffolded but not implemented", p.stdout)

    def test_status_after_ticking_boxes(self):
        out = self.scaffold(JS_PKG, JS_FILES)
        port = out / "PORT.md"
        text = port.read_text()
        text = text.replace("| `compare` | function | [x] | [x] | [ ] | [ ] |",
                            "| `compare` | function | [x] | [x] | [x] | [ ] |")
        port.write_text(text)
        p = run_cli("status", str(out), cache=out.parent / "cache")
        # compare is implemented; the first pending rung is lookup.
        self.assertIn("next: `lookup` is scaffolded but not implemented", p.stdout)

    def test_offline_missing_cache_dies(self):
        root = Path(tempfile.mkdtemp(prefix="rattle-port-test-"))
        p = run_cli("import", "npm:nosuch", "--out", str(root / "out"),
                    "--offline", cache=root / "empty-cache")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("no cached tarball", p.stderr)

    def test_force_re_scaffolds(self):
        out = self.scaffold(JS_PKG, JS_FILES)
        cache = out.parent / "cache"
        p = run_cli("import", "npm:demo", "--out", str(out), "--offline", cache=cache)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("--force", p.stderr)
        p = run_cli("import", "npm:demo", "--out", str(out), "--offline", "--force",
                    cache=cache)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_specs_and_proofs_shape(self):
        out = self.scaffold(JS_PKG, JS_FILES)
        specs = (out / "specs/Lib.antt").read_text()
        self.assertIn("from Prim.Native.Nat use suc, zero", specs)  # the standard import block
        self.assertIn("-- stub: compare", specs)
        proofs = (out / "proofs/Lib.antt").read_text()
        self.assertIn("mod proofs", proofs)


class DepTests(unittest.TestCase):
    def make_cache(self):
        root = Path(tempfile.mkdtemp(prefix="rattle-port-test-"))
        cache = root / "cache"
        cache.mkdir()
        return root, cache

    def cache_pkg(self, cache, pkg_json, files):
        root = Path(tempfile.mkdtemp(prefix="rattle-port-test-"))
        tgz = make_pkg(root, pkg_json, files)
        stem = pkg_json["name"].lstrip("@").replace("/", "_")
        (cache / ("%s-%s.tgz" % (stem, pkg_json["version"]))).write_bytes(tgz.read_bytes())

    def test_import_records_runtime_deps(self):
        root, cache = self.make_cache()
        self.cache_pkg(cache, JS_PKG, JS_FILES)
        out = root / "out"
        p = run_cli("import", "npm:demo", "--out", str(out), "--offline", cache=cache)
        self.assertEqual(p.returncode, 0, p.stderr)
        toml = (out / "rattle.toml").read_text()
        self.assertIn("[dependencies]", toml)
        self.assertIn('dep-a = "^1.0.0"', toml)
        port = (out / "PORT.md").read_text()
        self.assertIn("## Runtime dependencies", port)
        self.assertIn("`dep-a` (^1.0.0)", port)

    def test_dep_prints_porting_order(self):
        root, cache = self.make_cache()
        self.cache_pkg(cache, JS_PKG, JS_FILES)
        self.cache_pkg(cache, {"name": "dep-a", "version": "1.0.0", "main": "index.js"},
                       {"index.js": "module.exports = {}\n"})
        out = root / "demo"
        p = run_cli("import", "npm:demo", "--out", str(out), "--offline", cache=cache)
        self.assertEqual(p.returncode, 0, p.stderr)
        p = run_cli("dep", str(out), "--offline", cache=cache)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("dep-a@1.0.0", p.stdout)
        self.assertIn("no scaffold yet", p.stdout)
        self.assertIn("demo (this crate)", p.stdout)

    def test_dep_detects_sibling_scaffold(self):
        root, cache = self.make_cache()
        self.cache_pkg(cache, JS_PKG, JS_FILES)
        self.cache_pkg(cache, {"name": "dep-a", "version": "1.0.0", "main": "index.js"},
                       {"index.js": "module.exports = {}\n"})
        out = root / "demo"
        p = run_cli("import", "npm:demo", "--out", str(out), "--offline", cache=cache)
        self.assertEqual(p.returncode, 0, p.stderr)
        # The sibling convention: the ported dep crate sits next to the scaffold.
        sib = out.parent / "dep-a"
        sib.mkdir()
        (sib / "rattle.toml").write_text('[package]\nname = "dep-a"\n')
        p = run_cli("dep", str(out), "--offline", cache=cache)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("scaffolded at %s" % sib, p.stdout)

    def test_dep_cycle_guard(self):
        root, cache = self.make_cache()
        self.cache_pkg(cache, {"name": "cyc-a", "version": "1.0.0",
                               "dependencies": {"cyc-b": "*"}},
                       {"index.js": "module.exports = {}\n"})
        self.cache_pkg(cache, {"name": "cyc-b", "version": "1.0.0",
                               "dependencies": {"cyc-a": "*"}},
                       {"index.js": "module.exports = {}\n"})
        out = root / "cyc-a"
        p = run_cli("import", "npm:cyc-a", "--out", str(out), "--offline", cache=cache)
        self.assertEqual(p.returncode, 0, p.stderr)
        p = run_cli("dep", str(out), "--offline", cache=cache)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("cycle:", p.stdout)

    def test_dep_without_deps(self):
        root, cache = self.make_cache()
        self.cache_pkg(cache, DTS_PKG, DTS_FILES)
        out = root / "typed-demo"
        p = run_cli("import", "npm:typed-demo", "--out", str(out), "--offline", cache=cache)
        self.assertEqual(p.returncode, 0, p.stderr)
        p = run_cli("dep", str(out), "--offline", cache=cache)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("no runtime dependencies recorded", p.stdout)


if __name__ == "__main__":
    unittest.main()