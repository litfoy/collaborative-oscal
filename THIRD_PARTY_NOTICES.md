# Third-party notices

This repository contains project code and bundled third-party content.
Project code is licensed under Apache-2.0. Third-party assets and dependencies
retain their original licenses.

## Bundled non-code content

### NIST OSCAL JSON Schemas
- Location: `packages/oscal/src/collaborative_oscal_oscal/schemas/`
- Source: official `usnistgov/OSCAL` release assets
- Provenance and checksums: `docs/catalog-import.md`
- Version-pinned upstream license reference: `https://github.com/usnistgov/OSCAL/blob/v1.2.1/LICENSE.md`
- Applicable upstream statement (v1.2.1): public domain in the United States
  (17 U.S.C. 105), worldwide CC0 1.0 dedication, and NIST notice/attribution
  terms for redistribution and modifications
- Original notice text included at: `LICENSES/NIST-OSCAL-v1.2.1-LICENSE.md`
- Redistribution note: preserve provenance and schema integrity checks documented in `docs/catalog-import.md`

### NIST SP 800-53 Rev. 5 fixture
- Location: `apps/api/tests/fixtures/NIST_SP-800-53_rev5_catalog-min.json`
- Source: `usnistgov/oscal-content` release `v1.5.0`
- Provenance and checksum: `docs/catalog-import.md`
- Version-pinned upstream license reference: `https://github.com/usnistgov/oscal-content/blob/v1.5.0/LICENSE.md`
- Applicable upstream statement (v1.5.0): public domain in the United States,
  worldwide CC0 1.0 dedication, and NIST license notice terms
- Original notice text included at:
  `LICENSES/NIST-OSCAL-content-v1.5.0-LICENSE.md`
- Redistribution note: treat as third-party normative content

### NIST AI RMF Generative AI catalog
- Location: `examples/catalogs/nist-ai-rmf-gen-ai-1.0.0-catalog.json`
- Provenance metadata: `examples/catalogs/nist-ai-rmf-gen-ai-1.0.0-catalog.provenance.json`
- Upstream: `oscal-compass/oscal-content`
- Unmodified OSCAL representation by OSCAL Compass contributors, distributed under
  [Apache-2.0](https://github.com/oscal-compass/oscal-content/blob/56b1adba350b11f200636b94a64615b29fae33ed/LICENSE).
- Underlying publication: [NIST AI 600-1](https://doi.org/10.6028/NIST.AI.600-1).

### BSI Grundschutz++ content
- Locations:
  - `examples/catalogs/Grundschutz++-resolved_catalog.json`
  - `apps/api/tests/fixtures/Grundschutz++-resolved_catalog.json`
- Upstream repository: `BSI-Bund/Stand-der-Technik-Bibliothek`
- Pinned upstream commit: `c3f37859`
- Pinned upstream file:
  - `control_layer/Grundschutz++/Grundschutz++-resolved_catalog.json`
  - blob URL: `https://github.com/BSI-Bund/Stand-der-Technik-Bibliothek/blob/c3f37859/control_layer/Grundschutz%2B%2B/Grundschutz%2B%2B-resolved_catalog.json`
- Verified SHA-256 for upstream and both bundled copies:
  - `592410c513691c18631402db3982dda6a4530dd6f2960868a6999017d311fa28`
- License at the same commit: `CC-BY-SA-4.0`
  - license URL: `https://github.com/BSI-Bund/Stand-der-Technik-Bibliothek/blob/c3f37859/LICENSE`
- Attribution: Bundesamt fuer Sicherheit in der Informationstechnik (BSI)
- Redistribution status: redistributed unmodified from the pinned upstream file
- Provenance manifest: `examples/catalogs/Grundschutz++-resolved_catalog.provenance.json`

### EU AI Act catalog
- Location: `examples/catalogs/eu_ai_act_catalog.json`
- Provenance metadata: `examples/catalogs/eu_ai_act_catalog.provenance.json`
- Upstream repository: `olon-standards/eu-ai-act-oscal`
- Pinned upstream commit: `120c1126a83283ac180d3d5724ac1d57791b00cf`
- Pinned upstream file:
  - `catalogs/eu-ai-act/catalog.json`
  - blob URL: `https://github.com/olon-standards/eu-ai-act-oscal/blob/120c1126a83283ac180d3d5724ac1d57791b00cf/catalogs/eu-ai-act/catalog.json`
- License: `Apache-2.0`
  - license URL: `https://github.com/olon-standards/eu-ai-act-oscal/blob/120c1126a83283ac180d3d5724ac1d57791b00cf/LICENSE`
- Attribution: eu-ai-act-oscal contributors
- Redistribution status: unmodified. Apache-2.0 applies to the OSCAL representation, not the legislation.
- [Verbatim upstream NOTICE](LICENSES/eu-ai-act-oscal-NOTICE.txt), including copyright and Publications Office attribution.
- Source notice: the upstream project states that its catalog contains condensed, non-authoritative restatements of the regulation and directs users to the European Union Official Journal
  - notice URL: `https://github.com/olon-standards/eu-ai-act-oscal/blob/120c1126a83283ac180d3d5724ac1d57791b00cf/NOTICE`

Earlier installations may still export locally modified revisions of either catalog. The
unmodified status above applies only to current bundled copies, not those historical exports.

## Dependency license inventories

The committed inventories are generated from different evidence sources and
normalized to workspace-relative paths:
- `docs/npm-license-inventory.json`
- `docs/python-license-inventory.runtime.json`
- `docs/python-license-inventory.dev-and-runtime.json`

The npm inventory is produced by `license-checker` scanning the locally installed
dependency tree; the generator does not use a lockfile-only scan. The Python
inventories are produced by `pip-licenses` scanning temporary environments
synchronized from `uv.lock`, with platform/environment markers applied for the
generation host. The runtime inventory excludes development dependencies; the
development-and-runtime inventory includes them. These are not interchangeable
with the lockfile or proof of the contents of a particular distributed artifact.
See `docs/license-compliance-assessment.md` for scope and limitations.

Generation/normalization scripts:
- `scripts/normalize_license_inventory_paths.py`
- commands in `docs/dependency-upgrade-progress.md`

## License terms requiring review

The following license terms require review for the intended distribution model;
their presence is not, by itself, a conclusion that a dependency is incompatible:
- LGPL: `paramiko`, `psycopg`, `psycopg-binary`, `@img/sharp-libvips-darwin-arm64`
- MPL-2.0: `certifi`, `axe-core`
- orjson 3.13.0: `MPL-2.0 AND (Apache-2.0 OR MIT)`
- CC-BY-4.0: `caniuse-lite`
- BlueOak-1.0.0: `minimatch` 11.0.9, `lru-cache` 11.5.3, and
  `@isaacs/nonrecursive-glob-match` 1.1.0, as resolved in the current npm lockfile.
  The license obligations, inclusion in any particular distribution, and CNCF
  allowlist policy assessment are distinct questions. BlueOak-1.0.0 is not
  characterized as incompatible solely because it warrants further policy review.

The orjson expression is confirmed by its [version-specific upstream project
metadata](https://github.com/ijl/orjson/blob/3.13.0/pyproject.toml). The permissive
alternative does not remove the conjunctive MPL-2.0-covered part of the expression.
The Blue Oak identifiers are confirmed in the version-specific npm registry
metadata for [`minimatch` 11.0.9](https://registry.npmjs.org/minimatch/11.0.9),
[`lru-cache` 11.5.3](https://registry.npmjs.org/lru-cache/11.5.3), and
[`@isaacs/nonrecursive-glob-match` 1.1.0](https://registry.npmjs.org/@isaacs%2fnonrecursive-glob-match/1.1.0).

These findings are documented in detail with release-risk classification in
`docs/license-compliance-assessment.md`.

## License-text sources

- Apache-2.0 text: `LICENSE`
- CC-BY-4.0 text: `LICENSES/CC-BY-4.0.txt`
- CC-BY-SA-4.0 text: `LICENSES/CC-BY-SA-4.0.txt`
- NIST OSCAL v1.2.1 license notice: `LICENSES/NIST-OSCAL-v1.2.1-LICENSE.md`
- NIST OSCAL content v1.5.0 license notice:
  `LICENSES/NIST-OSCAL-content-v1.5.0-LICENSE.md`
- Python dependency license-file text selected from installed package metadata,
  where available: included in `docs/python-license-inventory.runtime.json` and
  `docs/python-license-inventory.dev-and-runtime.json` (`LicenseText` fields).
  These fields do not establish that all applicable license texts and notices are
  present or complete.
- npm dependency license file paths are listed in `docs/npm-license-inventory.json`
  (paths are workspace-relative; package files are not committed in this repository)
