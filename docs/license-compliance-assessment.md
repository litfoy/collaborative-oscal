# License compliance assessment

_Last updated: 2026-12-21_

This assessment documents current license posture for source-code distribution
and locally built Docker images used by contributors. It is not legal advice
and does not claim final legal compliance.

## Authoritative references used

- Apache License 2.0: https://www.apache.org/licenses/LICENSE-2.0
- CNCF copyright notices: https://github.com/cncf/foundation/blob/main/copyright-notices.md
- CNCF license notices: https://github.com/cncf/foundation/blob/main/license-notices.md
- CNCF allowlist policy: https://github.com/cncf/foundation/blob/main/policies-guidance/allowed-third-party-license-policy.md
- Linux Foundation generative AI guidance: https://www.linuxfoundation.org/legal/generative-ai
- DCO: https://developercertificate.org/
- Contributor Covenant: https://www.contributor-covenant.org/
- Contributor Covenant version 2.1 text: https://www.contributor-covenant.org/version/2/1/code_of_conduct.html
- Contributor Covenant version 2.1 license at its upstream tag commit (`8a3be1350b07f38b53bbc7073f765a48c4c53ce1`): https://github.com/EthicalSource/contributor_covenant/blob/8a3be1350b07f38b53bbc7073f765a48c4c53ce1/LICENSE.md

## Repository licensing state

- Root `LICENSE` remains unmodified Apache-2.0.
- Root `NOTICE` added with project and upstream attribution context.
- Project-owned source files now include:
  - `SPDX-License-Identifier: Apache-2.0`
  - `Copyright The Collaborative OSCAL Authors.`
- Project-authored documentation is licensed under CC-BY-4.0 with license text
  at `LICENSES/CC-BY-4.0.txt`; `README.md` and `README.de.md` define a
  rights-limited scope for project-authored material, not whole directories.
- `assets/README.md` records the qualified CC-BY-4.0 scope for the reviewed
  SVG vision diagram and excludes the PNG pending provenance/derivation review.
- `CODE_OF_CONDUCT.md` retains its existing Contributor Covenant v2.1 and
  Mozilla acknowledgements. The upstream v2.1 tag's `LICENSE.md` specifies
  CC-BY-4.0; the local attribution now links to that immutable upstream file
  and notes the local reporting adaptation. This file is not included in the
  project's separate authored-documentation grant.
- Third-party content and lockfiles were not relicensed or rewritten.

## Bundled third-party content review

### OSCAL schemas
- Bundled official NIST JSON Schemas are in
  `packages/oscal/src/collaborative_oscal_oscal/schemas/`.
- Provenance and per-version hashes are documented in `docs/catalog-import.md`.
- Action: keep as third-party assets with provenance preserved.

### Normative/example catalog content
- NIST SP 800-53 fixture:
  `apps/api/tests/fixtures/NIST_SP-800-53_rev5_catalog-min.json`
- NIST AI RMF GenAI catalog:
  `examples/catalogs/nist-ai-rmf-gen-ai-1.0.0-catalog.json`
  with provenance file
  `examples/catalogs/nist-ai-rmf-gen-ai-1.0.0-catalog.provenance.json`.
- BSI Grundschutz++ catalog copies:
  - `examples/catalogs/Grundschutz++-resolved_catalog.json`
  - `apps/api/tests/fixtures/Grundschutz++-resolved_catalog.json`
- Verified upstream provenance for BSI catalog:
  - upstream repo: `https://github.com/BSI-Bund/Stand-der-Technik-Bibliothek`
  - pinned commit: `c3f37859`
  - pinned path: `control_layer/Grundschutz++/Grundschutz++-resolved_catalog.json`
  - SHA-256 (upstream and both bundled copies):
    `592410c513691c18631402db3982dda6a4530dd6f2960868a6999017d311fa28`
  - license at same commit: `CC-BY-SA-4.0`
  - provenance manifest:
    `examples/catalogs/Grundschutz++-resolved_catalog.provenance.json`
  - redistribution state: unmodified copy

## Dependency inventory and reproducibility

Inventories retained and normalized to workspace-relative paths:
- `docs/npm-license-inventory.json`
- `docs/python-license-inventory.runtime.json`
- `docs/python-license-inventory.dev-and-runtime.json`

Local generation:
- `chmod +x scripts/generate_license_inventories.sh`
- `scripts/generate_license_inventories.sh`

CycloneDX SBOM generation (application dependencies only):
- `chmod +x scripts/generate_sboms.sh`
- `scripts/generate_sboms.sh`
- outputs under `artifacts/sbom/` (not committed)

CI artifact availability:
- `.github/workflows/ci.yml` includes `sbom` job on `push` and `pull_request`
- uploads `artifacts/sbom/` as `sbom-${GITHUB_SHA}`

## License classification summary

### Generally Apache-2.0-compatible permissive licenses
Examples observed in lockfile-derived inventories:
- MIT / BSD variants / ISC / Apache-2.0 / PSF-2.0 / 0BSD / MIT-0 / Unlicense

### Additional obligations or policy exceptions
These require explicit maintainer/legal review for release positioning:
- LGPL-2.1 (`paramiko`)
- LGPL-3.0-only (`psycopg`, `psycopg-binary`)
- LGPL-3.0-or-later (`@img/sharp-libvips-darwin-arm64`)
- MPL-2.0 (`certifi`, `orjson`, `axe-core`)
- CC-BY-4.0 (`caniuse-lite`)
- BlueOak-1.0.0 (`@isaacs/nonrecursive-glob-match`) and other non-core
  permissive licenses should be reviewed against the CNCF allowlist policy as a
  technical benchmark.

### Unknown/unclear licensing signals to track
- none currently identified for project-owned npm workspace packages after explicit
  `Apache-2.0` metadata was added.

## SBOM scope limitations

- The generated CycloneDX files model lockfile-resolved application dependencies
  for `apps/api` and `apps/web` only.
- These SBOMs are not complete OCI image SBOMs and do not enumerate base-image
  packages, OS packages, or runtime filesystem artifacts outside the application
  dependency graphs.

## Actual redistribution obligations (current distribution model)

For source-code distribution and locally built Docker images:
- preserve Apache-2.0 notices for project software
- preserve third-party notices and provenance records
- for bundled BSI Grundschutz++ catalog under CC-BY-SA-4.0, retain required
  attribution, include CC-BY-SA-4.0 license text, and indicate whether changes
  were made (current state: redistributed unmodified)

## Container distribution considerations

Compose/Docker references include third-party base images (e.g. Python, Node,
PostgreSQL, `ghcr.io/astral-sh/uv`).

For container redistribution readiness, maintainers must additionally verify:
- upstream image license terms and notice obligations,
- whether OCI image notice bundles are needed,
- binary-redistribution obligations for transitive native libraries.

## Actual obligations vs policy-reference exceptions

Actual legal/redistribution obligations for this project are determined by
applicable licenses of distributed artifacts (project code, project docs,
bundled third-party content, dependencies, and container bases).

The CNCF Allowlist License Policy is retained here as a neutral technical
reference for identifying license types that may require exception handling in
other governance contexts. It is not treated as a project objective, roadmap,
or affiliation requirement.

## CNCF allowlist policy assessment (technical reference)

This repository includes licenses commonly accepted for open-source projects,
but current lockfiles also include licenses that may require exception handling
under that policy reference.

No CNCF or Linux Foundation affiliation is claimed.

## CC-BY-4.0 documentation licensing scope (clarified)

To the extent that copyright or similar rights are held by the Collaborative
OSCAL contributors, project-authored documentation is made available under
CC-BY-4.0. The scope is limited to authored material and is stated consistently
in `README.md` and `README.de.md`.

Included scope:
- root documentation: `README.md`, `README.de.md`, `CONTRIBUTING.md`,
  `SECURITY.md`, `MAINTAINERS.md`, `AI_USAGE.md`, and `TECHNICAL_DEBT.md`
- the project-authored guide `assets/README.md` (not the whole `assets/`
  directory)
- project-authored Markdown under `docs/`, including ADRs and architecture
  documentation, only to the extent it is project-authored
- `assets/collaborative-oscal-vision.svg`, only to the extent that copyright or
  similar rights are held by Collaborative OSCAL contributors; details and
  recommended attribution are in `assets/README.md`

Excluded scope:
- software source code and scripts (Apache-2.0); third-party documentation and
  copied normative material; OSCAL catalogs and schemas; test fixtures;
  provenance manifests; generated dependency inventories and SBOMs;
  third-party graphical assets; license texts and third-party notices; and
  files carrying their own applicable licensing terms
- `CODE_OF_CONDUCT.md`'s Contributor Covenant material, which retains the
  upstream version 2.1 CC-BY-4.0 terms and is not included in the project's
  separate authored-documentation grant
- `assets/collaborative-oscal-vision.png`, pending verification of its
  derivation and rights provenance; repository co-commit and matching scale
  ratios alone do not establish that it is an authorized rendering of the SVG

## Graphical asset review

- The tracked assets are `collaborative-oscal-vision.svg` and
  `collaborative-oscal-vision.png`. Both were added in the same repository
  commit. The PNG is 2160 × 1065 pixels and the SVG viewBox is 1440 × 710; this
  proportional match is consistent with, but does not prove, a raster
  rendering relationship. PNG metadata names Inkscape as software but does not
  establish the source or rights history.
- Inspection of the SVG found vector shapes and text only: no embedded images,
  embedded fonts, external asset references, or identifiable third-party
  logos. Its font-family list names Inter and Arial as fallbacks but embeds no
  font files. The title uses “OSCAL” as text; this inspection was not trademark
  clearance and makes no determination about trademark rights.
- The diagram's creation was AI-assisted. No conclusion is made about AI
  provider terms, copyright eligibility, or exclusive ownership. The PNG is
  left outside the conditional license declaration until its source/derivation
  is verified. Neither image was modified in this work package.
- `assets/README.md` states the limited grant, transparent creation note,
  recommended attribution, third-party/trademark exclusions, and link to the
  local CC-BY-4.0 text. This review is not a comprehensive rights or legal
  review; provenance and entitlement should be revisited before representing
  either asset as unconditionally project-licensed.

## Contributor Covenant version 2.1 licensing finding

The upstream repository's `2.1` tag resolves to commit
`8a3be1350b07f38b53bbc7073f765a48c4c53ce1`. Its version-specific `LICENSE.md`
identifies the license as Creative Commons Attribution 4.0 International.
The official version 2.1 text identifies its source and version in its
Attribution section, consistent with the local attribution. Therefore the
local adapted Code of Conduct retains the upstream CC-BY-4.0 terms for Covenant
material; the existing Mozilla enforcement-ladder acknowledgement remains.
The local reporting details are identified as adaptation. This finding applies
to v2.1 and does not rely on the current/latest Covenant version.

This verifies the upstream licensing reference, not the completeness of local
attribution or a comprehensive legal assessment of the adaptation.

## Release blockers vs backlog

### Release blockers
- Approve handling for LGPL/MPL/CC-BY dependencies in intended distribution model.
- Define container redistribution notice strategy if container images are distributed.

### Backlog items
- Automate periodic inventory regeneration in CI.
- Add explicit workflow checks for SPDX header presence in new source files.
- Add documented legal-review checklist for release candidates.
