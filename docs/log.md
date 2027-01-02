---
type: Log
title: openstack-neutron-operator-kog — log
description: Curated chronological history of the OpenStack Neutron KOG blueprint — notable changes and decisions, not a generated changelog.
resource: oci://ghcr.io/krateo-blueprints/charts/openstack-neutron-operator-kog
tags: [kog, openstack, neutron, log, history]
timestamp: 2026-11-18T00:00:00Z
---

# Log

Curated history of notable changes and decisions. Newest first.

## 0.7.0 — the caller's token of the auth-bridge

- **What:** the auth-bridge can require the caller's token (`authBridge.callerToken`), and does by default. A Job of the chart makes the
  Secret once; or you name one of your own. See "The caller's token" in [configuration.md](configuration.md).
- **Breaking:** with the default, a request without an accepted token gets 401. A Configuration whose `tokenRef` names another value stops
  working at the upgrade, until it is changed. `authBridge.callerToken.required: false` keeps the earlier behaviour.
- **Upgrading:** point the `tokenRef` of every Configuration at that Secret. configuration.md has the steps, one of them without a gap.
- **Corrected in the auth-bridge:** a path that doesn't begin with `/` is refused with 400. An upload that its caller interrupts is ended. And a refused caller is told that the connection ends (`Connection: close`).
  Otherwise the controller could send its next create on a connection that was being closed. It got no answer then, and the object
  stayed at `CreateOutcomeUnanswerable` for good, also with the right token.
- **Docs:** set `spec.X-Openstack-Request-Id` when you create the object: adding or changing it later is not applied.

## 0.6.6 — a subnet, a port and a floating IP can be changed; a request identifier

0.6.5 was tagged but never published: its examples still named the version before it, and the release check refused it.

- **Why:** the update of these three kinds reused the create body, so every PUT carried `cidr`, `network_id` and
  `ip_version` (or `network_id`, or `floating_network_id`). Neutron refuses such a PUT as a whole (400 "Cannot update
  read-only attribute ip_version"), so no edit arrived, for instance of a subnet's DNS servers, and the controller
  repeated the call every few minutes. oasgen-provider's cut of the update body (1.1.0) could not help: this chart's
  own document declared the fields for the update.
- **What:** each of them has an update body of its own, with only what Neutron lets a PUT carry, and
  `compareScope: updatable`, as `NeutronNetwork` had already. An object that was stuck converges after the upgrade
  without being touched.
- **New:** an edit to a create-only field is refused with a message once the resource exists, for these kinds and for
  a network's `provider:*` attributes (`createOnlyPolicy`, on by default). Before, such an edit was either repeated for
  ever or lost. An installation on Kubernetes < 1.30, which already sets `tagUniquenessPolicy.enabled: false`, must
  set `createOnlyPolicy.enabled: false` too.
- **Gate:** `hack/validate-create-only-fields.py` now refuses an update body that declares an attribute Neutron marks
  read-only, and a policy that does not guard exactly the create-only fields.
- **New:** a floating IP can be released from its port: `port_id` accepts `null`.
- **New:** every kind has the optional field `spec.X-Openstack-Request-Id`, sent with the calls that create, change
  and delete the resource, which OpenStack records as the global request id (see
  [api.md](api.md#request-identifier)).

## 0.6.4 — the ConfigMap of `NeutronTag` survives going back a version

- **Why:** going back to a chart before 0.6.0 while `NeutronTag` objects exist left them in deletion for good
  (`configmaps "<release>-tag" not found`). The older chart does not have the kind, so Helm removed its ConfigMap,
  and the controller reads that document for the delete call. Everything else the delete needs stays: oasgen-provider
  holds the RestDefinition, the CRD, the controller and its rights until the last object is gone, and the auth-bridge,
  the credentials and the `NeutronTagConfiguration` belong to both versions or to the installation.
- **What:** `helm.sh/resource-policy: keep` on that ConfigMap. It also stays after an uninstall; the README says how to
  remove it. The kind, its CRD and the calls to OpenStack do not change.
- **Gate:** `hack/validate-kept-configmaps.py` refuses a kind added after 0.4.1 whose ConfigMap is not kept.

## 0.6.3 — a create Neutron refused for capacity is retried (#69)

A 409 on create used to leave the CR unresolved for good, because none of these kinds but `NeutronRouterInterface`
can check whether the object exists. Each create verb now declares `conflictNotCreated` on `NeutronError.type`:
a capacity refusal or a check within the request itself (`OverQuota`, and per kind `SubnetPoolQuotaExceeded`,
`OverlappingAllocationPools`, `GatewayConflictWithAllocationPools`, `NetworkMTUSubnetConflict`,
`IpAddressGenerationFailure`) stored nothing, so the create is retried. An "it exists" type and an `*InUse` type
naming an identity the CR sets are never listed, and lint refuses a render that lists one. The CR's condition
still shows only a bare 409, without the Neutron type. One case needs a check by hand: see
[api.md](api.md), "A 409 on create". Takes effect with oasgen-provider 1.6.0 or later; an older one ignores the
field. `0.6.2` was tagged on the same change but never published: the example still named 0.6.1, so the release
check stopped it before any chart was pushed.

## 0.6.1 — `NeutronTag` takes the installation's group on upgrade (#61)

`restdefinitions.tag.resourceGroup` now defaults to empty, which means `restdefinitions.network.resourceGroup`.
An installation upgraded from a chart without NeutronTag renders the new chart with values that name no group for
`tag`; the fixed default then created the kind in `network.openstack.krateo.io`, the group cannot change once the
CRD is generated, and the upgrade failed on every retry (`ResourceGroup is immutable`). Measured on an upgrade kit
(core-provider 2.13.184, oasgen-provider 1.18.0, a stand-in cloud): with the fix 5 of 5 starts kept the
installation's group, also after going back to 0.4.1 and forward again, where 0.6.0 failed 4 of 4; no network was
deleted. A first upgrade did not show the fault in that kit, even on 0.6.0. An installation created at 0.6.0 without
a group for `tag` keeps NeutronTag in the default group: that default was stored in the Composition, and the
upgrade is clean.

## 0.6.0 — `NeutronTag`: one tag per CR, other tags untouched (#59)

A new kind sets ONE tag on one network, subnet, port, router, security group, floating IP, subnet pool or trunk
through Neutron's single-tag endpoints (`PUT`/`GET`/`DELETE /v2.0/{resource_type}/{resource_id}/tags/{tag}`), and
never reads, replaces or removes another tag. That is what lets a platform copy its own tags (cost centre, owner,
environment) onto resources other people tag too: one CR per tag. The whole-set kinds stay, and own every tag of
their resource. `spec.tag` accepts letters, digits and `-_.:=` and never `.` or `..` (a URL path segment an
HTTP client would resolve, found in review). The observe is Neutron's list filtered by id and tag, not "confirm
a tag": the first real run found that Neutron 2026.1 answers 500 to every tag call once the resource is deleted,
so a tag whose network went first could never finish deleting. Measured against a stateful stand-in at oasgen-provider 1.18.0
(`hack/tag-standin`) and on a real OpenStack (`hack/tag-proof`). A minor bump: a new kind, nothing existing changes.

## 0.5.0 — `authBridge` refuses unknown keys under plain helm (#56)

`values.schema.json` closes `authBridge` with `additionalProperties: false`, so a mistyped key (say
`cloudSecret` for `cloudsSecret`) now makes `helm install` or `helm upgrade` fail, instead of being ignored
while the chart falls back to its default. Every key the known callers pass is declared. The minor bump is for
anyone installing the chart directly who passed an undeclared `authBridge` key: that was accepted before and is
refused now. Through Krateo nothing changes, measured on core-provider 2.13.186: its CRD generator does not carry
`additionalProperties: false` (core-provider#1026), so the cluster prunes an unknown key unless the client asks
for strict field validation, as `kubectl` does by default.

## 0.4.1 — the first published release with `authBridge.osInterface` required (#52, #53)

`authBridge.osInterface` has no default any more: set it to `public`, `internal` or `admin`, or the chart
refuses to render and names the key. The tag 0.4.0 has the same change but was never published: its release
check refused it because the example Composition still named `v0-3-0`, and nothing stamps `examples/`. 0.4.1 is
0.4.0 plus that version bump in the example and the docs.

## Unreleased — native tags (0.3.0)

New kinds `NeutronNetworkTags`, `NeutronSubnetTags` and `NeutronRouterTags` put real Neutron tags on a network,
subnet or router and restore them when they drift (README, `docs/api.md#native-tags`). Neutron takes tags only
through `PUT /v2.0/<resource>/{id}/tags` (replace-all): at `stable/2026.1` `neutron/extensions/tagging.py` makes
the attribute `allow_post: False, allow_put: False` for every taggable resource except ports, so neither the
resource's own `PUT` nor its `POST` can carry it. Each tag set is therefore a sub-resource kind of its own, and
`NeutronNetwork`, `NeutronSubnet` and `NeutronRouter` are unchanged.

- The tags array is declared `uniqueItems: true`, which rest-dynamic-controller compares as a set, so the order
  Neutron returns is not drift and an added, removed or changed tag is. That needs **oasgen-provider >= 0.62.0**
  (#617); the declared minimum in the README was 0.52.0.
- The get verb carries a `notFoundBody` (`(.tags // []) | length == 0`): `GET .../tags` answers 200 with an empty
  set for every existing resource, so without it a deleted CR never reads as gone and an emptied set never
  reaches `create`.
- **One owner per tag set, by construction.** A `ValidatingAdmissionPolicy` + binding per tag kind
  (`chart/templates/vap-tag-kinds.yaml`) requires `metadata.name == spec.<resource>_id` and makes the id
  immutable, so a second CR for one resource is an `AlreadyExists` instead of a ping-pong of PUTs, and deleting
  one cannot clear the other's tags. Needs Kubernetes >= 1.30 (`tagUniquenessPolicy.enabled: false` turns it off);
  `tagUniquenessPolicy.namespace` admits tag CRs in one namespace only, closing the cross-namespace gap that
  remains otherwise.
- The policy's resource, group and apiVersions are asserted equal to the CRD the generator produces
  (`render.CRDs`: `neutronnetworktags.network.openstack.krateo.io`, served `v2-0`), with the singular, another
  group and an unserved version as controls, because a policy naming a plural the CRD lacks is admitted and
  matches nothing. CI checks the same offline (`hack/validate-tag-kinds.py`, the "ends in s" rule); the real
  derivation is the Go test.
- New gate `hack/validate-tag-kinds.py` (CI), and `tests/oasgen-generator/` (run against an oasgen-provider
  checkout, see its README): the generated spec, and the real controller against a stub that follows Neutron's
  tag semantics. Not run against a live Neutron.

## Unreleased — a pre-release channel

`prerelease.yaml` (dispatch only) publishes a commit's chart to GHCR at `X.Y.Z-main.g<sha7>` (`-dev.g<sha7>` off
main), with the stamped CompositionDefinition and examples as a run artifact, so a live test can install a commit
through its CompositionDefinition before any tag exists. It never reaches the Marketplace index: permissions are
exactly `contents: read` and `packages: write`, no reusable workflow, no secret but `GITHUB_TOKEN`.
`hack/release-version.sh` decides the two version shapes and `hack/release-preflight` now refuses a pre-release
version for a tag; `hack/validate-prerelease-channel.py` (CI) checks all of it and mutates the workflow to prove
each check fires. Adapted from openstack-cinder-provider-kog. See `docs/release.md`, "Pre-releases".

## Unreleased — releases reach the helm index (0.2.1)

`appVersion` is now the `CHART_VERSION` placeholder, stamped from the tag like `version`. It was a literal
`"0.1.0"` through 0.2.0, which `app.kubernetes.io/version` then reported on every object (REPOSITORY.md R4).
Both the release's preflight and `lint.yaml` refuse a chart whose `version` or `appVersion` is not the
placeholder. The example Composition and the docs name `v0-2-1`. 0.2.1 changes nothing else: it is the first
release through the shared workflow.

The release was its own `release-tag.yaml`, which pushed to GHCR and never called the publisher, so
0.1.1, 0.1.2 and 0.2.0 were in GHCR and the Marketplace still listed 0.1.0. It is now a call to the shared
`release-oci`, which pushes, indexes the GHCR bytes in the `blueprints` channel and checks the served index
(PUBLISHING.md rule 1, REPOSITORY.md R5). The CompositionDefinition now ships inside the chart package, which
the index requires (rule 3); the earlier packages did not carry it. `lint.yaml` also runs on pushes to `main`,
which the release's lint check (rule 10) reads. The release-asset publisher and its race test, and the
check that read the old workflow's preflight pin, were retired with the workflow.

## 0.2.0 — provider networks, typed allocation pools, stricter CI and release gates

Summary of what `main` gained since 0.1.2. The detail is in the entries below.

- **Provider (external) networks (#39).** `NeutronNetwork` gains `provider:network_type`,
  `provider:physical_network` and `provider:segmentation_id` (`router:external` already existed), read back
  into `status.network`. They are create-only, enforced by the new `hack/validate-create-only-fields.py` gate
  and `compareScope: updatable`. `NeutronSubnet.allocation_pools` is a typed list of `{start, end}`. New
  sample `chart/samples/external-network.yaml`.
- **Known limit.** VLAN and tunnel networks with `provider:segmentation_id` must not be edited after creation
  until krateo-platformops/oasgen-provider#960 ships; flat networks are unaffected. Not tested against a live
  OpenStack.
- **CI and release.** The findby and status-field gates were extended (#22-#28); the Neutron Kinds are
  documented at `v2-0` (#21); every reusable workflow is pinned by commit SHA (#31-#35); charts are pushed
  through the pinned chart-push action (#32); the release preflight refuses an example Composition at
  another version, including a dashed one (#15, #35, #36); the release-notes race is survived when attaching
  the CompositionDefinition (#29, #30).
- **Examples and docs** now name `0.2.0` / `composition.krateo.io/v0-2-0`.

## 0.2.0 — external (provider) networks: `provider:*`, `router:external`, typed allocation pools

`NeutronNetwork` gains `provider:network_type` (enum flat, vlan, vxlan, gre, geneve, local),
`provider:physical_network` and `provider:segmentation_id` next to the existing `router:external`, and reads
all four back into `status.network`. A colon in a property name needed no mapping: oasgen-provider 0.80.0
rendered it into the CRD as-is (`oasgen-render`), the apiserver's own CRD validation accepted all eight
generated CRDs (`ValidateCustomResourceDefinition` from apiextensions-apiserver v0.35.1), and the field
path parser takes `network.provider:network_type`. The provider attributes are create-only (Neutron ML2
`_update_provider_network_attributes`, `stable/2026.1`), so the update body is a separate schema without them
and the RestDefinition declares `compareScope: updatable`; new gate `hack/validate-create-only-fields.py`
refuses that combination being broken. `NeutronSubnet.allocation_pools` is now a typed list of
`{start, end}` (it was an untyped object), and `gateway_ip` was already there. New sample
`chart/samples/external-network.yaml`.

**Not tested against a live OpenStack.** The CRD, the sample and the gates were checked offline.

**Limit until a rest-dynamic-controller fix ships.** rest-dynamic-controller sends the whole `spec.network` on
every update (it filters by the update schema's top-level keys only), and Neutron rejects a
`provider:segmentation_id` update on VLAN and tunnel networks even when the value is unchanged. So VLAN and
tunnel external networks with `provider:segmentation_id` must not be edited after creation. Flat networks are
unaffected. Read from source (oasgen-provider 0.80.0, Neutron stable/2026.1), not measured live.

## 0.2.0 — create reachability rests on evidence, not on a declared 404

Same `hack/validate-findby-identifiers.py` as keystone-kog's. rest-dynamic-controller decides absence
from the wire status, so a 404 declared in the OAS is not evidence. Only `notFoundBody` and
`notFoundCodes` pass automatically; anything else needs a `kog.openstack.krateo.io/get-absent-evidence`
citation. A get that tolerates 404 is warned about. `hack/README.md` names each declaration's
consuming file:line. Neutron has no create-reach candidate, and the summary line says so.

## 0.2.0 — findby gate: reachability, its oasgen floor, the inert findby+create shape

`hack/validate-findby-identifiers.py` is the same script as keystone-kog's. It refuses a findby that a
spec-buildable get makes unreachable, and reports create reachability. It states the oasgen-provider
floor its verdicts assume (0.52.0, #421) and reads the repository's minimum from the README, now
stated as `oasgen-provider >= 0.52.0`. A findby + get + create kind whose get declares no absence gets
its own "inert" verdict. `NeutronRouterInterface` has no get, so its findby stays reachable.

## 0.2.0 — status-field gate models a mapping's source removal

`hack/validate-status-fields.py` now knows that a response fieldMapping removes its source unless
the source is itself a destination (rest-dynamic-controller `fieldmapping.NormalizeResponseBody`).
So a status field read from a moved source is reported as staying empty. It also reads only the
observe verb's mappings. This is the same model as glance-kog's copy, whose `main()` is now
identical. The current definitions pass either way.

## 0.2.0 — findby gate: per-verb policy, both mapping lists, declared action-only kinds

`hack/validate-findby-identifiers.py` gets the same update as keystone-kog's. It reads
`identifiersMatchPolicy` from the findby verb (OR by default) and requires identifiers to exist in the
generated CR spec as well, reading request mappings from both lists. A never-matching findby passes
only with a declared `kog.openstack.krateo.io/findby-action-only` reason. `NeutronRouterInterface`
still passes: `router_id` comes from `device_id` and is a path parameter.

## 0.2.0 — the Neutron Kinds are `v2-0`, not `v1alpha1`; findby gate

- oasgen-provider serves each Neutron Kind at the version it derives from the OAS `info.version`. That
  is `"2.0"`, which becomes `v2-0` (oasgen-provider `internal/tools/render/render.go` `TargetVersion`,
  using plumbing `crdgen.NormalizeVersionName`). The README, docs, `values.schema.json` and samples said
  `v1alpha1`, which is only the `<Kind>Configuration` version, so applying a sample failed with "no matches
  for kind". That included the `NeutronRouterInterface` sample added in 0.1.2. Measured on keystone-kog
  (`"3.0"` → `v3-0`) with oasgen-provider 0.80.0; the rule is the same.
- New CI gate `hack/validate-findby-identifiers.py`, the same check keystone-kog 0.4.2 introduced: every
  findby identifier must be a key of the declared list item. `NeutronRouterInterface` passes, matching
  `router_id` lifted from `device_id`.

## 0.1.2 — `NeutronRouterInterface`; three status fields that never fill in

- New Kind **`NeutronRouterInterface`**: attaches a subnet to a router
  (`PUT /v2.0/routers/{router_id}/add_router_interface`) and detaches it on delete
  (`remove_router_interface`). Until now no Kind could do this — `NeutronRouter`'s update can set the
  external gateway but not internal interfaces. Toggle: `restdefinitions.router_interface.enabled`.
- It is observed with a **findby** over `GET /v2.0/ports` that genuinely matches an existing
  attachment, because Neutron answers a second attach with a permanent 400. The subnet is matched by
  Neutron's `fixed_ips=subnet_id=` filter; the router client-side, after a transform that keeps only
  router-interface ports. Rationale in [api.md](api.md#neutronrouterinterface--a-subnet-attached-to-a-router).
  **Not yet exercised against a live Neutron.**
- Found while auditing status fields: `NeutronSubnet`, `NeutronSecurityGroup` and
  `NeutronSecurityGroupRule` declare `<envelope>.status`, which Neutron's objects do not have, so those
  columns were always empty. They stay (oasgen-provider makes `additionalStatusFields` append-only), now
  documented, and a new failing CI job (`status-fields`) rejects any further status field its observe
  response cannot carry.

## 2026-08-11 — Adopt the OKF documentation standard

- Added the full OKF core doc set under [`docs/`](.): `index`, `overview`, `usage`, `configuration`,
  `api`, `examples`, `release`, `log`, plus [`llms.txt`](llms.txt).
- Gave the pre-existing [`quickstart.md`](quickstart.md) OKF frontmatter (`type: Runbook`).
- Moved the runnable example under a named directory, [`examples/neutron-operator/`](../examples/neutron-operator),
  with its own `README.md` (`type: Example`) and both manifests (operator Composition + sample CRs).
- Rewrote [`README.md`](../README.md) into the six standard sections.
- Wired the `lint-docs` CI job ([`.github/workflows/lint.yaml`](../.github/workflows/lint.yaml)).

## 0.1.0 — Initial release

- Krateo Operator Generator (KOG) packaging for **OpenStack Neutron networking v2.0**: networks,
  subnets, routers, ports, security groups, security-group rules and floating IPs as native
  Kubernetes CRs.
- One curated OpenAPI 3.0 subset per resource ([`chart/assets/`](../chart/assets)), bundled into a
  ConfigMap and referenced from a per-resource `RestDefinition` ([`chart/templates/rd-*.yaml`](../chart/templates)),
  reconciled by `oasgen-provider` + `rest-dynamic-controller`.
- Kinds prefixed `Neutron*` to avoid the crdgen Kind-vs-envelope-property collision; all under the
  `network.openstack.krateo.io` API group.
- Security-group rules modelled as immutable (create / get / delete only); CRUD resources carry an
  `update` verb (`PUT` with a partial body, the Neutron convention).
- Shipped the **auth-bridge**: a stateless openstacksdk Keystone-auth reverse proxy
  ([`chart/scripts/openstack-auth-proxy.py`](../chart/scripts/openstack-auth-proxy.py)) that discovers
  the `network` endpoint and injects a fresh `X-Auth-Token`, so the plain-HTTP controller works
  in-cluster without a public-DNS resolver trap.
- Per-resource `restdefinitions.<resource>.enabled` toggles and the `authBridge` config surface, typed
  by [`chart/values.schema.json`](../chart/values.schema.json).
