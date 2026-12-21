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
- `assets/README.md` documents the qualified CC-BY-4.0 licensing
  scope, provenance and recommended attribution for the project
  vision diagram in both SVG and PNG formats.
- `CODE_OF_CONDUCT.md` retains its existing Contributor Covenant v2.1 and
  Mozilla acknowledgements. The upstream v2.1 tag's `LICENSE.md` specifies
  CC-BY-4.0; the local attribution now links to that immutable upstream file
  and notes the local reporting adaptation. This file is not included in the
  project's separate authored-documentation grant.
- Third-party content and lockfiles were not relicensed or rewritten.

## Copyright notice convention

Collaborative OSCAL follows the general copyright notice
convention recommended by the Cloud Native Computing Foundation (CNCF).

Project-owned source files use the following notice,
adapted to the comment syntax of the respective file format:

    SPDX-License-Identifier: Apache-2.0
    Copyright The Collaborative OSCAL Authors.

Individual contributor names and copyright years are
intentionally omitted from the standard project notice
to reduce maintenance overhead.

Contributors retain their respective copyrights.
Existing third-party copyright and attribution notices
must be preserved.

The repository distributes the unmodified Apache License 2.0
text, including its original appendix and illustrative
copyright placeholders.

The adoption of these conventions does not imply affiliation
with or endorsement by the CNCF or the Linux Foundation.

References:

- https://www.apache.org/foundation/license-faq.html
- https://github.com/cncf/foundation/blob/main/copyright-notices.md
- https://github.com/cncf/foundation/blob/main/license-notices.md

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
- EU AI Act catalog: `examples/catalogs/eu_ai_act_catalog.provenance.json` and
  [original upstream notice](../LICENSES/eu-ai-act-oscal-NOTICE.txt).
- LIC-018: both current OSCAL representations are byte-identical to their pinned
  Apache-2.0 upstream files. Retain the license and applicable notices; see
  [third-party notices](../THIRD_PARTY_NOTICES.md). This is not a licensing statement
  about the underlying legislation or guidance. Previously enriched revisions remain
  exportable. Review applicable Apache-2.0 §4 modification notices and attribution
  before redistributing those historical files; restoration does not relabel them.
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

The generator does not derive all three inventories from lockfiles in the same
way. It runs `uv sync --locked` into temporary Python environments, once with
`--no-dev` and once with the development group included, then runs `pip-licenses`
against those installed environments. Platform and environment markers select
the dependencies applicable to the host used for generation; this is not a
cross-platform inventory. The reported license metadata and `LicenseText` come
from installed package metadata and the license file selected by `pip-licenses`
when available. A `LicenseText` field is not evidence that every applicable
license, notice, or complete upstream text is included; for example, the
orjson 3.13.0 row contains one Apache text while its declared SPDX expression is
compound.

For npm, `npx license-checker --json` scans the dependency tree installed at the
repository root; the script does not use a lockfile-only mode or first install
from `package-lock.json`. Its result can therefore differ from lockfile-resolved
dependencies and depends on the local installation present during generation.
The committed npm inventory is not an exhaustive listing of the current lockfile.
Neither inventory type establishes which components are present in an actual
release or container image.
The root and web workspace manifests declare `Apache-2.0`, but their entries in
the committed npm inventory are labeled `UNLICENSED` because they are private
workspace packages. Those generated labels do not reflect the manifest license
declarations and must not be used as their license classification.

Local generation:
- `chmod +x scripts/generate_license_inventories.sh`
- `scripts/generate_license_inventories.sh`

CycloneDX SBOM generation (application dependency graphs only):
- `chmod +x scripts/generate_sboms.sh`
- `scripts/generate_sboms.sh`
- outputs under `artifacts/sbom/` (not committed)

CI artifact availability:
- `.github/workflows/ci.yml` runs the `sbom` job on `push` and `pull_request`
- uploads generated `artifacts/sbom/` as `sbom-${GITHUB_SHA}`

## License classification summary

### Generally Apache-2.0-compatible permissive licenses
Examples observed in the generated inventories (whose inputs differ as described
above):
- MIT / BSD variants / ISC / Apache-2.0 / PSF-2.0 / 0BSD / MIT-0 / Unlicense

### Additional license terms requiring review
These require review for the intended distribution model; this list describes
license terms, not a conclusion that a dependency is incompatible:
- LGPL-2.1 (`paramiko`)
- LGPL-3.0-only (`psycopg`, `psycopg-binary`)
- LGPL-3.0-or-later (`@img/sharp-libvips-darwin-arm64`)
- MPL-2.0 (`certifi`, `axe-core`)
- orjson 3.13.0: `MPL-2.0 AND (Apache-2.0 OR MIT)`
- CC-BY-4.0 (`caniuse-lite`)
- BlueOak-1.0.0: `minimatch` 11.0.9, `lru-cache` 11.5.3, and
  `@isaacs/nonrecursive-glob-match` 1.1.0 are present in the current npm lockfile
  and inventory. Their license obligations, whether they are included in a
  particular distribution, and any CNCF allowlist policy assessment are separate
  questions. BlueOak-1.0.0 is not characterized here as incompatible solely
  because it warrants further policy review.

For orjson 3.13.0, the version-specific upstream project metadata declares the
expression above ([upstream `pyproject.toml`](https://github.com/ijl/orjson/blob/3.13.0/pyproject.toml)).
The Apache-2.0-or-MIT alternative does not remove the conjunctive MPL-2.0-covered
part of that expression. This version-specific classification is not generalized
to other orjson releases.

### Unknown/unclear licensing signals to track
- none currently identified for project-owned npm workspace packages after explicit
  `Apache-2.0` metadata was added.

## SBOM scope limitations

- The generator requests application dependency SBOMs: API dependencies are
  exported by `uv` from the locked project, and web dependencies by npm with
  `--package-lock-only`. It emits runtime-only and development-plus-runtime
  variants. These are not installed-environment inventories and are not complete
  inventories of what a release or running system distributes.
- A dependency SBOM is not a browser-delivered-software inventory: it does not
  establish exactly which dependency code is included in client bundles. Nor does
  it establish coverage of vendored or bundled components, native libraries,
  operating-system packages, or base-image and other OCI image contents.
- The generator merges repeated npm dependency references and checks JSON
  structure, CycloneDX format/version fields, and nonempty component arrays. It
  does not run an independent CycloneDX schema validator or prove semantic
  dependency coverage. Successful generation and structural checks alone do not
  establish completeness.
- CI runs the same generator and uploads the output under a `GITHUB_SHA`-named
  artifact. That workflow and artifact name do not establish semantic completeness;
  local generated SBOM files are not committed evidence of the contents of a
  particular CI artifact.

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
- `assets/collaborative-oscal-vision.svg` and
  `assets/collaborative-oscal-vision.png`, to the extent that
  copyright or similar rights are held by Collaborative OSCAL
  contributors. Provenance, licensing details and recommended
  attribution are documented in `assets/README.md`.

Excluded scope:
- software source code and scripts (Apache-2.0); third-party documentation and
  copied normative material; OSCAL catalogs and schemas; test fixtures;
  provenance manifests; generated dependency inventories and SBOMs;
  third-party graphical assets; license texts and third-party notices; and
  files carrying their own applicable licensing terms
- `CODE_OF_CONDUCT.md`, which documents the applicable upstream terms for
  Contributor Covenant v2.1 and identifies the local adaptation

## Graphical asset review

### Scope and provenance

The following graphical assets illustrate the Collaborative OSCAL
project vision:

- `assets/collaborative-oscal-vision.svg` — editable vector source.
- `assets/collaborative-oscal-vision.png` — raster representation
  of the same diagram.

The diagram was created specifically for Collaborative OSCAL
with AI assistance and human review.

### Technical verification

On 2026-12-21, the tracked PNG was independently reproduced from
the SVG using Inkscape 1.4 with an export width of 2160 pixels.

The resulting PNG was byte-identical to the tracked PNG.

Reproduction command, executed from the assets directory:

```bash
inkscape collaborative-oscal-vision.svg \
  -w 2160 \
  -o reproduced.png
cmp collaborative-oscal-vision.png reproduced.png
```

Verified SHA-256 checksums:

| Asset | SHA-256 |
| --- | --- |
| SVG | `67ffa4db8cf12677bf7cb288dcc24ebeb31b5722e7630a9388ca9d55167abc5d` |
| PNG | `65cdd9c39376e34279185e09f3bbebe63e006f7c637c98350899317104924302` |

Inspection of the SVG identified vector shapes and text.
No embedded images, embedded fonts, external asset references
or identifiable third-party logos were found.

The SVG references Inter and Arial in its font-family declarations.
Neither font is embedded.

### Licensing assessment

Both graphical representations are made available under
CC-BY-4.0 to the extent that copyright or similar rights
are held by the Collaborative OSCAL contributors.

Technical reproducibility establishes the correspondence between
the SVG and PNG representations. It does not independently
establish copyright ownership or licensing entitlement.

No determination is made regarding copyright eligibility of
AI-assisted material, exclusive ownership, AI provider terms
or trademark clearance.

Third-party rights and trademarks remain unaffected.

The applicable licensing statement, AI assistance disclosure
and recommended attribution are documented in
[assets/README.md](../assets/README.md).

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
