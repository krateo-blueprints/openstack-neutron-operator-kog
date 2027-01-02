<p align="center">
  <img src="docs/krateo-loves-neutron.png" alt="Krateo loves OpenStack Neutron" width="900"/>
</p>

# openstack-neutron-operator-kog

## What is this

A Krateo Operator Generator (KOG) blueprint that turns **OpenStack Neutron (networking v2.0)**
resources into native Kubernetes custom resources — no hand-written controller, just a curated
OpenAPI subset per resource plus the generic
[`rest-dynamic-controller`](https://github.com/krateo-platformops/rest-dynamic-controller), wired up by
[`oasgen-provider`](https://github.com/krateo-platformops/oasgen-provider).

`kubectl apply` a `NeutronNetwork` / `NeutronSubnet` / … CR and it is reconciled into a real Neutron
object.

| Kind | Neutron API | Verbs |
|------|-------------|-------|
| `NeutronNetwork` | `/v2.0/networks` | create / get / update / delete |
| `NeutronSubnet` | `/v2.0/subnets` | create / get / update / delete |
| `NeutronRouter` | `/v2.0/routers` | create / get / update / delete |
| `NeutronRouterInterface` | `/v2.0/routers/{router_id}/add_router_interface` · `remove_router_interface` | create / findby / delete (immutable) |
| `NeutronPort` | `/v2.0/ports` | create / get / update / delete |
| `NeutronSecurityGroup` | `/v2.0/security-groups` | create / get / update / delete |
| `NeutronSecurityGroupRule` | `/v2.0/security-group-rules` | create / get / delete (immutable) |
| `NeutronFloatingIP` | `/v2.0/floatingips` | create / get / update / delete |
| `NeutronNetworkTags` · `NeutronSubnetTags` · `NeutronRouterTags` | `/v2.0/{networks,subnets,routers}/{id}/tags` | create / get / update / delete (the whole tag set) |
| `NeutronTag` | `/v2.0/{resource_type}/{resource_id}/tags/{tag}` | create / get / delete (one tag; every other tag is left alone) |

`NeutronNetwork` and `NeutronSubnet` can declare an OpenStack **external (provider) network**:
`router:external`, `provider:network_type`, `provider:physical_network`, `provider:segmentation_id`, and on
the subnet `gateway_ip` and `allocation_pools`. These need an admin-scoped `clouds.yaml`, and the
`provider:*` attributes are create-only — see [docs/api.md](docs/api.md#external-provider-networks) and
[`chart/samples/external-network.yaml`](chart/samples/external-network.yaml).

**Native tags.** Tags are real Neutron tags, visible to `openstack network show` and to every Neutron
filter (`?tags=`, `?tags-any=`), not an annotation. Neutron takes them only through
`PUT /v2.0/<resource>/{id}/tags`, so each taggable resource has a companion `Neutron<Resource>Tags` kind:
`spec.<resource>_id` (the id, for example `status.network.id`) and `spec.tags` (a set of bare strings, by
convention `key=value`). The CR owns the whole set: a tag added or removed out of band, or a changed value, is
drift and is restored, and deleting the CR removes every tag. A tag CR must be **named after the id it tags**
(`metadata.name == spec.<resource>_id`, immutable), enforced by a `ValidatingAdmissionPolicy` the chart ships, so a
resource has one owner of its tag set: this needs **Kubernetes >= 1.30**, or `tagUniquenessPolicy.enabled: false`.
See [docs/api.md](docs/api.md#native-tags).

**One tag, other tags untouched.** `NeutronTag` sets exactly one tag (`spec.resource_type`, `spec.resource_id`,
`spec.tag`) on a network, subnet, port, router, security group, floating IP, subnet pool or trunk, and never
reads, replaces or removes any other. Use it when other people or tools also tag the resource, for example to
copy a platform's tags onto it: one CR per tag. The `Neutron<Resource>Tags` kinds above **own every tag** of
their resource and remove tags they do not list, so do not use both on one resource. See
[docs/api.md](docs/api.md#one-tag-neutrontag).

Every resource payload is envelope-wrapped (`{network:{…}}`, `{subnet:{…}}`, …), so each Kind is prefixed
`Neutron*` to avoid the crdgen Kind-vs-property collision. (The router-interface actions are not
envelope-wrapped; `NeutronRouterInterface` keeps the prefix for consistency.) All Kinds share the API group
`network.openstack.krateo.io`.

**Auth:** the generated controller speaks plain HTTP and can't do Keystone token exchange. This chart
ships a small **auth-bridge** ([`chart/scripts/openstack-auth-proxy.py`](chart/scripts/openstack-auth-proxy.py))
that authenticates with a `clouds.yaml`, discovers the `network` endpoint, and injects a fresh
`X-Auth-Token` on every call — in-cluster, no public-DNS resolver trap.

## Install

Requires **oasgen-provider >= 1.1.0**: `NeutronRouterInterface` uses `itemsPath`, a findby
`responseTransform`, response `fieldMapping` and `identifiersMatchPolicy` ([docs/api.md](docs/api.md)), and
the tag kinds rely on a `uniqueItems: true` array being compared as a set (0.62.0, #617), so that the order
Neutron returns tags in is not drift. From 1.1.0 (#960) an update sends only what
its request declares; before, a change of a subnet, port or floating IP also carried fields that Neutron refuses to change.
CI reads this minimum (`hack/validate-findby-identifiers.py`), so keep it the one place the version
is stated.

The tag kinds' one-owner guard and the refusal of an edit to a create-only field are `ValidatingAdmissionPolicy`
objects, so the cluster must be **Kubernetes >= 1.30** (GA there); on an older one install with
`--set tagUniquenessPolicy.enabled=false --set createOnlyPolicy.enabled=false`.

Prerequisite — the Krateo KOG provider in the cluster:

```bash
helm repo add krateo https://charts.krateo.io && helm repo update
helm upgrade --install oasgen-provider krateo/oasgen-provider -n krateo-system --create-namespace
```

Supply the admin `clouds.yaml` in a Secret, then install the operator:

```bash
kubectl -n krateo-system create secret generic neutron-clouds --from-file=clouds.yaml=clouds.yaml

helm upgrade --install neutron-kog \
  oci://ghcr.io/krateo-blueprints/charts/openstack-neutron-operator-kog \
  -n krateo-system --create-namespace \
  --set authBridge.osInterface=internal \
  --set authBridge.upstreamEndpoint=http://neutron-server.openstack.svc.cluster.local:9696 \
  --set authBridge.callerToken.secretName=neutron-token
```

The auth-bridge can require the caller's token, and does by default. The chart makes it in the Secret named above; name that
Secret in the `tokenRef` of every `Neutron*Configuration`. Before you update from 0.6.6 or older, read "Upgrading from a release
without the caller's token" in [docs/configuration.md](docs/configuration.md).

> [!IMPORTANT]
> **Install once per cluster, by one route: the chart or the Composition, not
> both.**

Or install it as a Krateo Composition:

```bash
kubectl apply -f compositiondefinition.yaml
kubectl apply -f examples/neutron-operator/composition.yaml
```

## Configure

All configuration is [`chart/values.yaml`](chart/values.yaml), typed by
[`chart/values.schema.json`](chart/values.schema.json):

- `restdefinitions.<resource>.enabled` — toggle each of the eight resources (network, subnet, router,
  router_interface, port, security_group, security_group_rule, floatingip).
- `authBridge.*` — the Keystone-auth proxy: `cloudsSecret`, `osCloud`, `serviceType`, `osInterface`,
  `upstreamEndpoint` (empty = auto-discover), `callerToken`, `image`, `service`, `resources`.

Full reference: [docs/configuration.md](docs/configuration.md).

## Going back a version, and uninstalling

Delete the `NeutronTag` objects first and wait until they are gone; then go back to a chart before 0.6.0, or
uninstall. If you went back with some still there, delete them before you go forward again: the kind's
`RestDefinition` is already being deleted and goes away with the last object.

**One ConfigMap stays on purpose:** `<release>-tag`, the OpenAPI document of `NeutronTag`. The controller needs
it to delete the objects that are still there, so Helm leaves it in place (`helm.sh/resource-policy: keep`) when you
go back to a chart before 0.6.0, switch the kind off, or uninstall. It holds no credential and runs nothing. The
same release takes it over when it has the kind again; an install under another name or in another namespace is not
affected. Once no `NeutronTag` is left, remove it:

```bash
kubectl -n <namespace> get configmap -l app.kubernetes.io/name=openstack-neutron-operator-kog   # what is there
kubectl -n <namespace> delete configmap <release>-tag
```

Versions 0.6.0 to 0.6.3 do not have this. Before going back from one of them, set it on the installed ConfigMap:
`kubectl -n <namespace> annotate configmap <release>-tag helm.sh/resource-policy=keep`.

## Examples

- [examples/neutron-operator](examples/neutron-operator/README.md) — install the operator as a
  Composition, then create sample Neutron CRs (network, subnet, security group, rule).
- Sample Neutron CRs are also bundled at
  [chart/samples/network-resources.yaml](chart/samples/network-resources.yaml).

```bash
kubectl -n krateo-system apply -f chart/samples/network-resources.yaml
kubectl -n krateo-system get neutronnetworks.network.openstack.krateo.io -w
```

Cross-resource references are by OpenStack UUID — read the id from the referenced CR's
`status.<envelope>.id` and wire it into the dependent CR (e.g. `NeutronSubnet.spec.subnet.network_id`),
or sequence them with a Composition. `NeutronSecurityGroupRule` is immutable — change a rule by
deleting and recreating the CR. `NeutronRouterInterface` attaches a subnet to a router
(`spec.router_id` + `spec.subnet_id`, not envelope-wrapped); both ids are its identity, so it is
immutable too.

## Docs

- [docs/index.md](docs/index.md) — the doc bundle map
- [docs/overview.md](docs/overview.md) — architecture: the KOG model, the auth-bridge, the naming convention
- [docs/usage.md](docs/usage.md) — install, supply creds, apply CRs, verify
- [docs/configuration.md](docs/configuration.md) — the whole values surface
- [docs/api.md](docs/api.md) — the CompositionDefinition and the generated Neutron CRDs
- [docs/examples.md](docs/examples.md) — the runnable examples
- [docs/release.md](docs/release.md) — how a release ships
- [docs/log.md](docs/log.md) — curated history
- [docs/quickstart.md](docs/quickstart.md) — end-to-end walkthrough with Horizon screenshots
- [docs/llms.txt](docs/llms.txt) — one-line-per-file index for LLMs

## Develop & release

The chart is published to `oci://ghcr.io/krateo-blueprints/charts/openstack-neutron-operator-kog` by
the shared `release-oci` workflow, called by [`.github/workflows/release-oci.yaml`](.github/workflows/release-oci.yaml), which also indexes it in the krateo-blueprints helm index,
on a SemVer git tag that matches `chart/Chart.yaml` `version` (no `v` prefix):

```bash
git tag 0.1.0 && git push origin 0.1.0
```

Documentation is linted on pull requests by the `lint-docs` job
([`.github/workflows/lint.yaml`](.github/workflows/lint.yaml)). See [docs/release.md](docs/release.md)
for the full runbook.

## License

Apache-2.0 — see [LICENSE](LICENSE).
