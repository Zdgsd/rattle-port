#!/usr/bin/env python3
# Copyright 2026 Zdgsd
# SPDX-License-Identifier: Apache-2.0
"""rattle-port — port npm packages to Rattle (v0).

  rattle-port import npm:<name>[@version] [--out DIR] [--offline] [--force]
  rattle-port status DIR
  rattle-port dep DIR [--offline]

`import` fetches a package from the npm registry, reads its public API
surface (the `.d.ts` files when the package ships types, the JS entry file
otherwise), counts its tests, and scaffolds a Rattle crate: MODULE.bazel,
BUILD.bazel, rattle.toml, antt-project.json, src/lib.rt with one stub per
export, specs/Lib.antt, proofs/Lib.antt, and PORT.md — the per-function
rung tracker. `status` reads PORT.md and rattle.toml back and prints the
table. `dep DIR` reads a scaffold's recorded runtime dependencies and
prints the porting order: dependencies first (resolved recursively from
the cache, cycle-guarded), this crate last, each row marked scaffolded,
pending, or NOT CACHED.

Tarballs cache under .cache/ next to this script (override with
RATTLE_PORT_CACHE). `--offline` reads the cache and touches no network.

What v0 does not do: translate JavaScript, port dependencies, or prove
anything. It extracts, scaffolds and tracks. The implement and prove rungs
stay human; see PORT.md in every scaffold.
"""

import argparse
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

VERSION = "0.2.0"
REGISTRY = "https://registry.npmjs.org"
CACHE = Path(os.environ.get(
    "RATTLE_PORT_CACHE",
    str(Path(__file__).resolve().parent / ".cache"),
))

# The AnTT import block every .antt file in the ecosystem starts from
# (unused imports are harmless).
IMPORT_BLOCK = """\
from Prim.Native.Nat use suc, zero
from RattleGenerated.Prelude use
    Bool, Err, List, None, Ok, Option, Result, Some, [], bit_and, bit_or, bit_xor, cond, drop, eqb, false,
    inl, inr, leb, length, ltb, max, min, not, pos, refl, take, true, ℕ, ℤ, ⊤, ◌%◌, ◌&&◌, ◌*◌, ◌*ℤ◌, ◌++◌,
    ◌+◌, ◌+ℤ◌, ◌-◌, ◌-ℤ◌, ◌/◌, ◌<◌, ◌<ℤ◌, ◌>◌, ◌^◌, ◌||◌, ◌↔◌, ◌∷◌, ◌≡◌, ◌≢◌, ◌≤◌, ◌≤ℤ◌, ◌≥◌, ◌⊎◌
from Rattle.core.specs.Lemmas.Unsafe.Elements use
    at_back, at_bound, at_front, at_set, at_set_other, at_set_same, at_take, drop_next, has_some,
    swap_permutes, take_next
from native.List use
    elements, get_elem?, get_elem?-eq-get_or, get_elem?-eq-none, get_or, lengths, replicate, set
from std.List use Perm, append-nil, append_assoc, map, reverse
use std.List.Perm
from std.Path use ap, subst, sym, ◌∙◌"""

ROW_RE = re.compile(
    r"^\|\s*`([^`]+)`\s*\|\s*([a-z]+)\s*\|\s*\[( |x)\]\s*\|"
    r"\s*\[( |x)\]\s*\|\s*\[( |x)\]\s*\|\s*\[( |x)\]\s*\|\s*$", re.M)


def die(msg):
    sys.exit("rattle-port: %s" % msg)


# ---------------------------------------------------------------- registry


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "rattle-port/%s" % VERSION})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        die("registry said %s for %s" % (e.code, url))
    except (urllib.error.URLError, OSError) as e:
        die("fetching %s failed: %s (try --offline)" % (url, e))


def cache_stem(name):
    return name.lstrip("@").replace("/", "_")


def cached_tarball(name, version):
    """The cached tarball for name@version, or None."""
    p = CACHE / ("%s-%s.tgz" % (cache_stem(name), version))
    return p if p.exists() else None


def latest_cached(name):
    """The newest cached tarball for name, by version. Returns (path, version)."""
    if not CACHE.is_dir():
        return None, None
    best, best_key = None, None
    for p in CACHE.glob("%s-*.tgz" % cache_stem(name)):
        m = re.match(r"(.+)-(\d+(?:\.\d+)*)\.tgz$", p.name)
        if not m or m.group(1) != cache_stem(name):
            continue
        key = tuple(int(g) for g in m.group(2).split("."))
        if best_key is None or key > best_key:
            best, best_key = p, key
    if best is None:
        return None, None
    return best, re.match(r".+-(\d+(?:\.\d+)*)\.tgz$", best.name).group(1)


def download(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": "rattle-port/%s" % VERSION})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            dest.write_bytes(r.read())
    except (urllib.error.URLError, OSError) as e:
        die("fetching %s failed: %s" % (url, e))


def resolve_tgz(name, pinned, offline):
    """Returns (tarball path, version). Offline reads .cache/ only."""
    if offline:
        if pinned:
            p = cached_tarball(name, pinned)
            if p is None:
                die("no cached tarball for %s@%s in %s" % (name, pinned, CACHE))
            return p, pinned
        p, v = latest_cached(name)
        if p is None:
            die("no cached tarball for %s in %s — run once online, or drop a "
                "tarball in as %s-<version>.tgz" % (name, CACHE, cache_stem(name)))
        return p, v
    pack = json.loads(http_get(REGISTRY + "/" + urllib.parse.quote(name, safe="@/")).decode())
    versions = pack.get("versions") or {}
    if not versions:
        die("npm:%s has no versions" % name)
    if pinned:
        if pinned not in versions:
            die("npm:%s has no version %s (registry has %d versions)"
                % (name, pinned, len(versions)))
        version = pinned
    else:
        version = (pack.get("dist-tags") or {}).get("latest")
        if not version:
            die("npm:%s has no dist-tags.latest" % name)
    p = cached_tarball(name, version)
    if p is None:
        CACHE.mkdir(parents=True, exist_ok=True)
        p = CACHE / ("%s-%s.tgz" % (cache_stem(name), version))
        url = versions[version]["dist"]["tarball"]
        download(url, p)
    return p, version


def extract_tgz(tgz):
    """Untar into a temp dir. Returns (root, tmp); root holds package/ contents."""
    tmp = Path(tempfile.mkdtemp(prefix="rattle-port-"))
    kw = {"filter": "data"} if sys.version_info >= (3, 12) else {}
    with tarfile.open(tgz) as tf:
        tf.extractall(tmp, **kw)
    root = tmp / "package"
    return (root if root.is_dir() else tmp), tmp


# ---------------------------------------------------------------- API surface


def find_dts(root, pkg):
    """The .d.ts files: package.json 'types'/'typings', else root *.d.ts."""
    declared = pkg.get("types") or pkg.get("typings")
    if declared:
        p = root / declared
        return [p] if p.is_file() else []
    return sorted(root.glob("*.d.ts"))


def entry_js(root, pkg):
    """The JS entry file: main/exports, else index.js."""
    main = pkg.get("main")
    ex = pkg.get("exports")
    if not main and isinstance(ex, str):
        main = ex
    elif not main and isinstance(ex, dict):
        main = next((v for v in ex.values() if isinstance(v, str)), None)
    p = root / (main or "index.js")
    return p if p.is_file() else (root / "index.js")


def classify(name, root):
    """Look up how the package defines `name`: (kind, signature line).

    Two passes over the sources: class/function declarations win over plain
    assignments, so `exports.charset = charset` next to
    `function charset (type) {` classifies as the function it aliases.
    """
    lines = []
    for f in sorted(root.rglob("*.js")):
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines += [ln.strip() for ln in text.splitlines()]
    esc = re.escape(name)
    patterns = [
        (r"(?:export )?class %s\b" % esc, "class"),
        (r"(?:export )?(?:const|let|var) %s\s*=\s*(?:async\b|\(|function)" % esc, "function"),
        (r"(?:export )?function %s\s*\(" % esc, "function"),
    ]
    for pat, kind in patterns:
        for s in lines:
            if re.match(pat, s):
                return kind, s
    for s in lines:
        if (re.match(r"(?:export )?(?:const|let|var) %s\s*=" % esc, s)
                or re.match(r"%s\s*=\s*\S" % esc, s)
                or re.match(r"(?:exports|module\.exports)\.%s\s*=\s*(?:\{|\[|Object\.)" % esc, s)):
            return "value", s
    return "function", ""


def split_top(body):
    """Split an object-literal body on its top-level commas."""
    items, depth, cur = [], 0, ""
    for ch in body:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            items.append(cur)
            cur = ""
        else:
            cur += ch
    items.append(cur)
    return [it.strip() for it in items if it.strip()]


def match_brace(text, open_idx):
    depth = 0
    for i in range(open_idx, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return i
    return -1


def extract_api(root, pkg, dts_files):
    """Returns (exports, source_note). Each export: {name, kind, sig, src}.

    With .d.ts files the surface is their `export declare ...` lines (regex,
    not a TypeScript parse). Without them, the JS entry file's export
    assignments — `exports.x =`, `module.exports = { ... }`, `export x` —
    are collected and each name is classified against the package's sources.
    """
    exports = {}

    def add(name, kind, sig, src):
        if name not in exports:
            exports[name] = {"name": name, "kind": kind, "sig": sig, "src": src}

    if dts_files:
        for path in dts_files:
            text = path.read_text(encoding="utf-8", errors="replace")
            rel = str(path.relative_to(root))
            for m in re.finditer(r"^export (?:declare )?function (\w+)([^;{]*)", text, re.M):
                add(m.group(1), "function",
                    ("function %s%s" % (m.group(1), m.group(2))).strip(), rel)
            for kind, pat in (("class", r"^export (?:declare )?class (\w+)"),
                              ("type", r"^export (?:declare )?(?:type|interface) (\w+)"),
                              ("value", r"^export (?:declare )?const (\w+)")):
                for m in re.finditer(pat, text, re.M):
                    add(m.group(1), kind, m.group(0).strip(), rel)
            for m in re.finditer(r"^export \{([^}]*)\}", text, re.M):
                for item in split_top(m.group(1)):
                    nm = item.split(" as ")[-1].strip().strip("'\"")
                    if nm:
                        add(nm, "function", "", rel)
        return list(exports.values()), "%s ships .d.ts" % ", ".join(
            str(p.relative_to(root)) for p in dts_files)

    entry = entry_js(root, pkg)
    if not entry.is_file():
        return [], "no entry file found (main: %r)" % (pkg.get("main") or "index.js")
    text = entry.read_text(encoding="utf-8", errors="replace")
    rel = str(entry.relative_to(root))
    m = re.search(r"module\.exports\s*=\s*\{", text)
    if m:
        close = match_brace(text, m.end() - 1)
        if close > 0:
            for item in split_top(text[m.end():close]):
                nm, _, val = item.partition(":")
                nm = nm.strip().strip("'\"")
                if nm:
                    add(nm, "function", val.strip() if val else "", rel)
    for m in re.finditer(r"^(?:exports|module\.exports)\.(\w+)\s*=\s*([^\n;]+)", text, re.M):
        add(m.group(1), "function", m.group(2).strip(), rel)
    for m in re.finditer(r"^export (?:function|class|const) (\w+)", text, re.M):
        add(m.group(1), "function", m.group(0).strip(), rel)
    for name, exp in exports.items():
        kind, sig = classify(name, root)
        exp["kind"], exp["sig"] = kind, sig
    return list(exports.values()), "%s (no .d.ts in the tarball)" % rel


def collect_deps(root, pkg):
    """Runtime dependencies from package.json: [(name, range), ...] in
    declaration order. devDependencies and peerDependencies do not count:
    the port needs runtime deps only."""
    deps = pkg.get("dependencies") or {}
    return [(n, r) for n, r in deps.items()]


def collect_tests(root, pkg):
    """Test files (tests/ or test/ dirs, *.test.* anywhere) + the test script."""
    found = []
    for d in ("tests", "test"):
        p = root / d
        if p.is_dir():
            found += sorted(f for f in p.rglob("*") if f.is_file())
    found += sorted(f for f in root.rglob("*.test.*") if f.is_file())
    return list(dict.fromkeys(found)), (pkg.get("scripts") or {}).get("test")


# ---------------------------------------------------------------- scaffold


def render_module(ctx):
    return """# Copyright 2026
# SPDX-License-Identifier: Apache-2.0

\"\"\"The %(crate)s package, ported from npm:%(name)s@%(version)s.\"\"\"

module(name = "%(crate)s")

bazel_dep(name = "rattle")

# v0: the rattle module is local. Uncomment once a checkout sits at this path:
# local_path_override(module_name = "rattle", path = "../../rattle-src/rattle")
""" % ctx


def render_build(ctx):
    return """load("@rattle//bazel:rules.bzl", "rattle_library")

rattle_library(
    name = "%(crate)s",
    proved = False,  # rung 3+: flip per function as proofs land (PORT.md)
    deps = ["@rattle//library/std"],
)
""" % ctx


def render_rattle_toml(ctx):
    out = ["""[package]
name = "%(crate)s"
version = "%(version)s"
targets = ["x86_64-linux"]
proved = false
""" % ctx]
    if ctx.get("deps"):
        out.append("\n[dependencies]\n")
        for name, rng in ctx["deps"]:
            out.append('%s = "%s"\n' % (name, rng))
    return "".join(out)


def render_antt_project(ctx):
    return json.dumps({
        "name": ctx["crate"],
        "mounts": {
            "std": "../../rattle-src/antt/lib",
            "native": "../../rattle-src/antt/lib/native",
        },
        "native-extensions": ["nat"],
    }, indent=2) + "\n"


def render_lib_rt(ctx):
    out = ["// Copyright 2026", "// SPDX-License-Identifier: Apache-2.0", ""]
    out.append("//! %(crate)s — ported from npm:%(name)s@%(version)s by rattle-port." % ctx)
    out.append("//! Rung 1: the crate shape and the stubs exist; every body is `todo!()`.")
    out.append("//! The signatures below quote the upstream declarations. v0 does not")
    out.append("//! translate JavaScript: each function is re-implemented by hand (PORT.md).")
    out.append("")
    out.append('#![targets("x86_64-linux")]')
    out.append("")
    for e in ctx["exports"]:
        if e["kind"] == "function":
            head = "/// npm:%s@%s" % (ctx["name"], ctx["version"])
            if e["sig"]:
                out.append("%s — `%s` (%s)" % (head, e["sig"], e["src"]))
            else:
                out.append("%s exports `%s` (%s)." % (head, e["name"], e["src"]))
            out.append("pub fn %s() {" % e["name"])
            out.append("    todo!()")
            out.append("}")
            out.append("")
        else:
            out.append("// npm:%s@%s exports `%s` as a %s (%s). v0 scaffolds"
                       % (ctx["name"], ctx["version"], e["name"], e["kind"], e["src"]))
            out.append("// functions only; this lands at rung 3 (PORT.md).")
            out.append("")
    return "\n".join(out)


def render_specs(ctx):
    out = ["-- Copyright 2026", "-- SPDX-License-Identifier: Apache-2.0", ""]
    out.append("-- Rung 2 stub: the spec twins land with the proof loop, one AnTT")
    out.append("-- contract per function. The import block below is the standard one")
    out.append("-- every .antt file in the ecosystem starts from.")
    out.append("")
    out.append(IMPORT_BLOCK)
    out.append("")
    for e in ctx["exports"]:
        if e["kind"] != "function":
            continue
        sig = " — npm signature: `%s`" % e["sig"] if e["sig"] else ""
        out.append("-- stub: %s%s" % (e["name"], sig))
    return "\n".join(out) + "\n"


def render_proofs():
    return """-- Copyright 2026
-- SPDX-License-Identifier: Apache-2.0

from RattleGenerated.Prelude use ThisTarget
mod proofs ⦃this_target : ThisTarget⦄ where

from Rattle.core.specs.Lemmas.Auto use auto

pub ruleset default_tactic = auto
"""


def render_port_md(ctx):
    out = ["# PORT.md — porting npm:%(name)s@%(version)s to Rattle" % ctx, ""]
    out.append("Generated by rattle-port %s on %s. The tool did rungs 1–2:" % (VERSION, ctx["date"]))
    out.append("it extracted the API and scaffolded the crate. Rungs 3–4 are human")
    out.append("work: implement each stub, then prove it. Tick the boxes as you go;")
    out.append("`rattle-port status .` reads this file back.")
    out.append("")
    out.append("API surface extracted from: %s." % ctx["source"])
    out.append("")
    if ctx.get("deps"):
        out.append("## Runtime dependencies")
        out.append("")
        out.append("Recorded from package.json `dependencies` (devDependencies")
        out.append("and peerDependencies excluded — the port needs runtime deps")
        out.append("only). Port each one first; `rattle-port dep .` prints the")
        out.append("full porting order.")
        out.append("")
        for name, rng in ctx["deps"]:
            out.append("- `%s` (%s)" % (name, rng))
        out.append("")
    out.append("## Rung tracker")
    out.append("")
    out.append("| export | kind | extracted | scaffolded | implemented | proved |")
    out.append("| --- | --- | --- | --- | --- | --- |")
    for e in ctx["exports"]:
        out.append("| `%s` | %s | [x] | [x] | [ ] | [ ] |" % (e["name"], e["kind"]))
    if not ctx["exports"]:
        out.append("| _(no exports found)_ | | | | | |")
    out.append("")
    out.append("## Upstream tests")
    out.append("")
    if ctx["test_script"]:
        out.append("- test script (package.json): `%s`" % ctx["test_script"])
    if ctx["tests"]:
        out.append("- test files in the tarball: %d" % len(ctx["tests"]))
        for t in ctx["tests"]:
            out.append("  - `%s`" % t)
    else:
        out.append("- test files in the tarball: 0 — the published tarball ships")
        out.append("  none (see package.json `files`). Port the cases that matter by hand.")
    out.append("")
    out.append("## Next rungs — what this tool does NOT do")
    out.append("")
    out.append("- **Translate arbitrary JavaScript.** The stubs are `todo!()`; the JS")
    out.append("  bodies are not translated. Each function is re-implemented in Rattle.")
    if ctx.get("deps"):
        out.append("- **Port dependencies.** The npm deps listed above are not")
        out.append("  ported or vendored here; stubs assume them. Run")
        out.append("  `rattle-port dep .` for the porting order, then port each")
        out.append("  dependency the same way before this crate's rung 4.")
    else:
        out.append("- **Port dependencies.** npm deps (e.g. `mime-db`) are not ported or")
        out.append("  vendored here; stubs assume them until a dependency is ported too.")
    out.append("- **Prove f64.** Float behaviour is out of reach of the current proof")
    out.append("  loop; functions over f64 land last, if at all.")
    out.append("- **Parse TypeScript fully.** Extraction is regex: declarations it does")
    out.append("  not recognise are missing from the table. Check the upstream README.")
    return "\n".join(out) + "\n"


def write_scaffold(out, ctx):
    for d in ("src", "specs", "proofs"):
        (out / d).mkdir(parents=True, exist_ok=True)
    (out / ".gitignore").write_text("bazel-*\n")
    (out / "MODULE.bazel").write_text(render_module(ctx))
    (out / "BUILD.bazel").write_text(render_build(ctx))
    (out / "rattle.toml").write_text(render_rattle_toml(ctx))
    (out / "antt-project.json").write_text(render_antt_project(ctx))
    (out / "src" / "lib.rt").write_text(render_lib_rt(ctx))
    (out / "specs" / "Lib.antt").write_text(render_specs(ctx))
    (out / "proofs" / "Lib.antt").write_text(render_proofs())
    (out / "PORT.md").write_text(render_port_md(ctx))


# ---------------------------------------------------------------- commands


def cmd_import(args):
    spec = args.spec
    if spec.startswith("npm:"):
        spec = spec[len("npm:"):]
    m = re.match(r"^((?:@[^/]+/)?[^@]+)@([^@]+)$", spec)
    if m:
        name, pinned = m.group(1), m.group(2)
    else:
        name, pinned = spec, None
    if not name or " " in name:
        die("bad package spec %r — expected npm:<name>[@version]" % args.spec)

    crate = name.split("/")[-1]
    out = Path(args.out) if args.out else Path(name.lstrip("@").replace("/", "-"))
    if (out / "PORT.md").exists() and not args.force:
        die("%s/PORT.md already exists — pass --force to re-scaffold" % out)

    tgz, version = resolve_tgz(name, pinned, args.offline)
    root, tmp = extract_tgz(tgz)
    try:
        pkg_path = root / "package.json"
        pkg = json.loads(pkg_path.read_text(encoding="utf-8")) if pkg_path.is_file() else {}
        dts = find_dts(root, pkg)
        exports, source = extract_api(root, pkg, dts)
        tests, test_script = collect_tests(root, pkg)
        deps = collect_deps(root, pkg)
        ctx = {
            "name": name, "version": version, "crate": crate,
            "exports": exports, "tests": tests, "test_script": test_script,
            "deps": deps,
            "source": source, "date": time.strftime("%Y-%m-%d"),
        }
        write_scaffold(out, ctx)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    funcs = [e for e in exports if e["kind"] == "function"]
    others = [e for e in exports if e["kind"] != "function"]
    rows = [
        ("exports", "%d (%d function stubs, %d class/type/value stubs) [source: %s]"
         % (len(exports), len(funcs), len(others), source)),
        ("tests", "%d test file(s) in the tarball%s"
         % (len(tests), " (test script: %r)" % test_script if test_script else "")),
        ("scaffold", str(out)),
        ("next", "implement `%s` in src/lib.rt, then prove it (PORT.md rung 3)" % funcs[0]["name"]
         if funcs else "no function exports found — check the upstream README"),
    ]
    width = max(len(k) for k, _ in rows)
    print("rattle-port: npm:%s@%s -> %s" % (name, version, out))
    print()
    for k, v in rows:
        print("  %-*s  %s" % (width, k, v))


def cmd_status(args):
    d = Path(args.dir)
    manifest = d / "rattle.toml"
    port = d / "PORT.md"
    if not manifest.is_file() or not port.is_file():
        die("%s has no rattle.toml/PORT.md — is it a rattle-port scaffold?" % d)
    pkg = tomllib.loads(manifest.read_text(encoding="utf-8"))["package"]
    text = port.read_text(encoding="utf-8")
    rows = ROW_RE.findall(text)
    print("rattle-port status %s" % d)
    print()
    print("  crate   %s %s, proved = %s (rattle.toml)"
          % (pkg.get("name", "?"), pkg.get("version", "?"), pkg.get("proved", False)))
    print()
    if not rows:
        print("  (no rung rows found in PORT.md)")
        return
    print("  | %-24s | %-9s | %-9s | %-9s | %-9s |" % ("export", "extracted", "scaffolded", "implemented", "proved"))
    print("  |%s|%s|%s|%s|%s|" % ("-" * 26, "-" * 11, "-" * 11, "-" * 11, "-" * 11))
    counts = [0, 0, 0, 0]
    for name, _kind, *boxes in rows:
        cells = ["[x]" if b == "x" else "[ ]" for b in boxes]
        for i, b in enumerate(boxes):
            if b == "x":
                counts[i] += 1
        print("  | %-24s | %-9s | %-9s | %-9s | %-9s |" % ("`%s`" % name, *cells))
    print()
    print("  summary: %d extracted, %d scaffolded, %d implemented, %d proved (of %d)"
          % (counts[0], counts[1], counts[2], counts[3], len(rows)))
    pending = [n for n, _k, e, s, i, _p in rows if e == "x" and s == "x" and i != "x"]
    if pending:
        print("  next: `%s` is scaffolded but not implemented (PORT.md rung 3)" % pending[0])
    elif counts[2] and not counts[3]:
        print("  next: prove the implemented functions (PORT.md rung 4)")


def cmd_dep(args):
    d = Path(args.dir)
    manifest = d / "rattle.toml"
    if not manifest.is_file():
        die("%s has no rattle.toml — is it a rattle-port scaffold?" % d)
    pkg = tomllib.loads(manifest.read_text(encoding="utf-8"))
    deps = pkg.get("dependencies") or {}
    print("rattle-port dep %s" % d)
    print()
    if not deps:
        print("  no runtime dependencies recorded — port this crate directly.")
        return

    state = {}   # name -> (version, cached, scaffolded_path)
    order = []   # post-order: dependencies land before their dependents

    def visit(name, stack):
        if name in state:
            return
        if name in stack:
            print("  cycle: %s -> %s (recursion cut)" % (" -> ".join(stack + [name]), name))
            state[name] = ("?", False, None)
            return
        stack = stack + [name]
        p, version = latest_cached(name)
        cached = p is not None
        if p is None and not args.offline:
            try:
                p, version = resolve_tgz(name, None, False)
                cached = True
            except SystemExit:
                pass
        own = []
        if p is not None:
            root, tmp = extract_tgz(p)
            try:
                pp = root / "package.json"
                pj = json.loads(pp.read_text(encoding="utf-8")) if pp.is_file() else {}
                own = [n for n, _ in collect_deps(root, pj)]
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        # The sibling convention: a ported dependency crate sits next to this
        # scaffold, named after its npm name (scope/@ stripped).
        sibling = d.parent / cache_stem(name)
        scaffolded = sibling if (sibling / "rattle.toml").is_file() else None
        for o in own:
            visit(o, stack)
        # State is recorded AFTER recursion: a cycle back to a package still
        # on the stack must hit the cycle branch, not the memo.
        state[name] = (version or "?", cached, scaffolded)
        order.append(name)

    for name in deps:
        visit(name, [])

    print("  porting order (dependencies first, this crate last):")
    n = 0
    for name in order:
        n += 1
        version, cached, scaffolded = state[name]
        marks = []
        if cached:
            marks.append("cached")
        else:
            marks.append("NOT CACHED (run `import npm:%s` online, or drop the"
                         " tarball in .cache/)" % name)
        if scaffolded:
            marks.append("scaffolded at %s" % scaffolded)
        else:
            marks.append("no scaffold yet")
        print("    %d. %s@%s  %s" % (n, name, version, "; ".join(marks)))
    print("    %d. %s (this crate)" % (n + 1, pkg.get("package", {}).get("name", d.name)))


def main():
    ap = argparse.ArgumentParser(
        prog="rattle-port",
        description="Port npm packages to Rattle: extract the public API, collect "
                    "the tests, scaffold the crate, track the rungs.",
    )
    ap.add_argument("--version", action="version", version="rattle-port %s" % VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)
    imp = sub.add_parser("import", help="import an npm package and scaffold its crate")
    imp.add_argument("spec", help="npm:<name>[@version]")
    imp.add_argument("--out", help="output directory (default ./<name>)")
    imp.add_argument("--offline", action="store_true", help="read .cache/ only, no network")
    imp.add_argument("--force", action="store_true", help="re-scaffold over an existing PORT.md")
    st = sub.add_parser("status", help="print a scaffold's rung table")
    st.add_argument("dir", help="the scaffold directory")
    dp = sub.add_parser("dep", help="print a scaffold's porting order (deps first)")
    dp.add_argument("dir", help="the scaffold directory")
    dp.add_argument("--offline", action="store_true", help="read .cache/ only, no network")
    args = ap.parse_args()
    if args.cmd == "import":
        cmd_import(args)
    elif args.cmd == "dep":
        cmd_dep(args)
    else:
        cmd_status(args)


if __name__ == "__main__":
    main()