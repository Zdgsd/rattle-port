# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.0] - 2026-12-21

### Added

- `dep DIR [--offline]` — the dependency-resolution mode. `import` now
  records package.json `dependencies` (runtime deps only; dev/peer
  excluded) in `rattle.toml` and PORT.md. `dep` reads them back and
  prints the porting order: each dependency resolved recursively from
  the cache (online fallback to the registry), cycle-guarded, ordered
  dependencies-first, and marked cached/NOT CACHED and
  scaffolded/no-scaffold-yet. The sibling convention is honoured: a
  ported dependency crate sitting next to the scaffold (named after its
  npm name) is reported as scaffolded. Five new tests; 14 total.

## [0.1.0] - 2026-12-20

### Added

- `rattle-port` — the npm-to-Rattle porting tool (v0). One Python file,
  same style as rattle-pm and buzztail.
  - `import npm:<name>[@version] [--out DIR] [--offline] [--force]` —
    resolve the package against `https://registry.npmjs.org` (tarballs
    cache under `.cache/`, `--offline` reads the cache only), read
    package.json (name, version, dependencies, main/exports, test
    script), extract the public API surface (from `.d.ts` files when the
    package ships types, from the JS entry file's export assignments
    otherwise, classified against the package's sources), collect test
    files (tests/ or test/ dirs, `*.test.*`), and scaffold the Rattle
    crate: MODULE.bazel, BUILD.bazel (`rattle_library` proved = False),
    rattle.toml, antt-project.json, src/lib.rt with one `todo!()` stub
    per exported function (the upstream declaration line quoted in each
    doc comment), specs/Lib.antt with the standard import block,
    proofs/Lib.antt, and PORT.md — the per-function rung tracker
    (extracted -> scaffolded -> implemented -> proved) plus the
    "next rungs" honesty section. Prints a status table: exports
    found, tests collected, scaffold path, next action.
  - `status DIR` — read PORT.md/rattle.toml, print the rung table and
    the next pending rung.
  - Tests: nine unittest cases over fixture packages (JS and typed),
    run end to end through the CLI with `--offline`.