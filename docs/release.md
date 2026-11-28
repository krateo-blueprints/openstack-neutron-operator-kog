---
type: Runbook
title: openstack-neutron-operator-kog — release
description: How a release ships — a SemVer git tag runs the shared release-oci workflow, which stamps the chart and the CompositionDefinition, pushes to GHCR, and indexes the same bytes in the krateo-blueprints helm index the Marketplace installs from.
resource: oci://ghcr.io/krateo-blueprints/charts/openstack-neutron-operator-kog
tags: [kog, openstack, neutron, release, oci, ghcr]
timestamp: 2026-11-28T00:00:00Z
---

# Release

The chart is published by [`release-oci.yaml`](../.github/workflows/release-oci.yaml), which calls the
organisation's shared `release-oci` workflow (krateo-platformops/.github, pinned by commit SHA). It pushes
the chart to GHCR and then indexes the same bytes in the krateo-blueprints helm index (channel
`blueprints`), which is where the Marketplace reads its versions from. A chart that is in GHCR and not in
the index is not published (krateo-blueprints/charts PUBLISHING.md rule 1).

## What ships

- The Helm chart under [`chart/`](../chart), pushed to
  `oci://ghcr.io/krateo-blueprints/charts/openstack-neutron-operator-kog:<tag>`.
- The CompositionDefinition, shipped inside the chart package as `openstack-neutron-operator-kog/compositiondefinition.yaml`.
- The same package, in the `blueprints` index.

In git, both [`chart/Chart.yaml`](../chart/Chart.yaml) `version` and
[`compositiondefinition.yaml`](../compositiondefinition.yaml) `spec.chart.version` are the
`CHART_VERSION` placeholder. The release stamps both from the tag, so neither is bumped by hand.

## How a release is cut

1. Bump the example Composition's apiVersion to the new version, merged on `main`. crdgen derives the
   Composition's apiVersion from the chart version (`0.1.3` → `composition.krateo.io/v0-1-3`), and a
   CompositionDefinition at that version serves only that one. Nothing stamps `examples/`, so this is
   the one hand edit:
   - [`examples/neutron-operator/composition.yaml`](../examples/neutron-operator/composition.yaml)
     `apiVersion` (required; the release refuses without it), and
   - the derivation examples in [usage.md](usage.md), [api.md](api.md),
     [`examples/neutron-operator/README.md`](../examples/neutron-operator/README.md) and the pin at the
     top of [`docs/llms.txt`](llms.txt) (prose; not checked).
2. Push a **SemVer tag**, with no `v` prefix:

   ```bash
   git tag X.Y.Z
   git push origin X.Y.Z
   ```

If a check refuses the release, nothing has been published yet. Fix the cause on `main`, delete the tag
(locally and on the remote), and push it again.

## What the workflow does

On a tag matching `[0-9]+.[0-9]+.[0-9]+`:

1. **preflight** (this repository): the commit being released has a successful `lint.yaml` run (rule 10),
   `chart/Chart.yaml` `version` is `CHART_VERSION`, and the CompositionDefinition installs `CHART_VERSION`.
2. **release-oci** (shared, pinned by SHA):
   - runs the shared release preflight: a plain `X.Y.Z` (rule 13), then this repository's [`hack/release-preflight`](../hack/release-preflight), which refuses the release unless every `composition.krateo.io` Composition under `examples/` names `v<tag with dots as dashes>`;
   - checks `CHARTS_PUBLISH_TOKEN` for presence and shape before anything is pushed;
   - stamps `CHART_VERSION`, copies `compositiondefinition.yaml` from the repository root into the chart and
     verifies it installs `oci://ghcr.io/krateo-blueprints/charts/openstack-neutron-operator-kog` at this version;
   - runs the index content gate for channel `blueprints` (rules 2 and 3);
   - pushes to GHCR, pulls the chart back from GHCR and indexes those bytes through `publish-chart`;
   - waits until the served index lists the version and `helm pull --repo` installs it anonymously (rule 8).
3. **release-notes** writes the release body.

A run is idempotent for a version that is already in GHCR: a package whose contents match what GHCR holds
is skipped, not pushed again, and is still sent to the index. Re-running a release that pushed and then
failed to index therefore finishes it. A run whose contents differ from the published version is refused.

## After the tag

The CompositionDefinition to register is the one inside the released chart:

```console
$ helm pull oci://ghcr.io/krateo-blueprints/charts/openstack-neutron-operator-kog --version X.Y.Z --untar
```

There is no separate GitHub release asset for it from the first release made through `release-oci`.
Earlier releases keep the `compositiondefinition.yaml` asset they were given.

## Dry run

`release-oci.yaml` can be dispatched by hand, and a manual run is a rehearsal unless `dry_run` is unchecked.
A dispatch has a branch as its ref, so it must be given `chart_version`. It builds from the branch, so it
cannot publish a version that a tag already released.

## Pre-merge and PR checks

`lint.yaml` runs on every pull request and every push to `main`, so a released commit has a lint run
(rule 10). Documentation is linted by the `lint-docs` job, which reuses
`krateo-platformops/.github/.github/workflows/lint-docs.yaml`. Keep the core doc set, frontmatter and
[`docs/llms.txt`](llms.txt) links valid; see [log.md](log.md) for the history.

Every reusable workflow this repository calls is pinned by full commit SHA with its release in a comment,
and [`.github/dependabot.yml`](../.github/dependabot.yml) proposes each newer release as a reviewed PR
(PUBLISHING.md rule 9).
