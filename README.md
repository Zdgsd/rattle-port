# rattle-port

[![Stars](https://img.shields.io/github/stars/Zdgsd/rattle-port?style=social)](https://github.com/Zdgsd/rattle-port) [![Release](https://img.shields.io/github/v/release/Zdgsd/rattle-port)](https://github.com/Zdgsd/rattle-port/releases) [![Rattle](https://img.shields.io/badge/rattle-porting-tool-blue)](https://github.com/anthropics/rattle)

Port npm packages to Rattle. **v0: extract, scaffold, track. Correctness stays
with proofs and tests.**

The porting workflow is tedious in a known order: read the package, find its
public API, note what it tests, set up the Rattle crate, then climb rungs —
extract, scaffold, implement, prove — one function at a time. `rattle-port`
automates the first half of that order and keeps the state. It does not
pretend to translate JavaScript into verified Rattle; every stub it writes is
a `todo!()` waiting for a human.

```console
$ rattle-port import npm:semver --out semver
rattle-port: npm:semver@7.8.6 -> semver

  exports   46 (38 function stubs, 8 class/type/value stubs) [source: index.js (no .d.ts in the tarball)]
  tests     0 test file(s) in the tarball (test script: 'tap')
  scaffold  semver
  next      implement `parse` in src/lib.rt, then prove it (PORT.md rung 3)

$ rattle-port status semver
  crate   semver 7.8.6, proved = False (rattle.toml)

  | export | extracted | scaffolded | implemented | proved |
  | `parse` | [x] | [x] | [ ] | [ ] |
  | `valid` | [x] | [x] | [ ] | [ ] |
  ...
  summary: 46 extracted, 46 scaffolded, 0 implemented, 0 proved (of 46)
  next: `parse` is scaffolded but not implemented (PORT.md rung 3)
```

| Command | Does |
|---|---|
| `import npm:<name>[@version]` | Fetch the tarball (registry lookup, cached under `.cache/`), read package.json, extract the public API surface, collect the test files, scaffold the crate, print a status table |
| `import ... --out DIR` | Scaffold into `DIR` (default `./<name>`) |
| `import ... --offline` | Read the cached tarball under `.cache/`, touch no network |
| `import ... --force` | Re-scaffold over an existing `PORT.md` |
| `status DIR` | Read `PORT.md`/`rattle.toml`, print the rung table |
| `dep DIR [--offline]` | Print the porting order: the crate's runtime dependencies first (resolved recursively from the cache, cycle-guarded), the crate itself last — each row marked cached/NOT CACHED and scaffolded/no scaffold yet |

## What the scaffold contains

- `MODULE.bazel` (`module <name>`, `bazel_dep rattle`, commented
  `local_path_override`), `BUILD.bazel` (`rattle_library` with `proved = False`),
  `rattle.toml` (`[package]`, target `x86_64-linux`, `proved = false`),
  `antt-project.json` with the standard mounts
- `src/lib.rt`: one `todo!()` stub per extracted function, each with the
  upstream declaration line quoted in its doc comment. Class/type/value
  exports get a comment instead of a stub: v0 scaffolds functions only.
- `specs/Lib.antt`: the standard import block plus one stub line per function
- `proofs/Lib.antt`: the standard proof skeleton
- `PORT.md`: the rung tracker. One row per exported function,
  `extracted -> scaffolded -> implemented -> proved`, with `rattle-port status`
  reading the boxes back.

## API extraction, honestly

With `.d.ts` files (package.json `types`/`typings`, or root `*.d.ts`), the
surface comes from their `export declare function/class/type/const` lines.
Without them, the tool parses the JS entry file's export assignments
(`exports.x =`, `module.exports = { ... }`, `export x`) and classifies each
name against the package's sources (function vs class vs value). Either way it
is regex, not a TypeScript parse: a declaration form it does not recognise is
simply missing from the table. Check the upstream README when a function is
missing.

Neither semver nor mime-types ships types in its tarball, so both run through
the JS path. `--offline` reads `.cache/<stem>-<version>.tgz`; drop a tarball in
by hand and an offline import works without a prior online run.

## What v0 does not do

- **Translate arbitrary JavaScript.** Stubs are `todo!()`; the JS bodies are
  not translated. Each function is re-implemented in Rattle.
- **Port dependencies.** npm deps (mime-types needs mime-db) are listed, not
  ported or vendored. `rattle-port dep` prints the porting order; stub
  implementations assume them until a dependency is ported too.
- **Prove f64.** Float behaviour is out of reach of the current proof loop.
- **Find tests in the wild.** Published tarballs often ship no test files
  (both semver and mime-types do); the scaffold then carries the package's
  test *script* and says so.

Python >= 3.11, nothing else. The tool is one file, `rattle-port.py`, in the
style of [rattle-pm](https://github.com/Zdgsd/rattle-pm) and its `buzztail`
half.

## Tests

```console
$ python3 -m unittest discover -s tests -v
```

Nine tests build fixture packages in temp dirs (a JS package, a typed one),
run the CLI end to end through `--offline`, and check the scaffold file by
file. The real-network path is exercised by hand: `import npm:semver` and
`import npm:mime-types` both run clean from this box.