---
type: API
title: openstack-neutron-operator-kog — API
description: The CompositionDefinition CRD that registers this blueprint, the generated Composition CR, and the eight generated Neutron CRDs (Kinds, API group, envelope-shaped spec/status, and verb-to-HTTP mappings).
resource: oci://ghcr.io/krateo-blueprints/charts/openstack-neutron-operator-kog
tags: [kog, openstack, neutron, api, crd, compositiondefinition]
timestamp: 2026-11-18T00:00:00Z
---

# API

This component exposes two layers of API:

1. the **CompositionDefinition** that registers the chart as a Krateo Composition, and
2. the **generated Neutron CRDs** that `oasgen-provider` produces from the RestDefinitions.

## CompositionDefinition CRD

The registration lives in [`compositiondefinition.yaml`](../compositiondefinition.yaml):

```yaml
apiVersion: core.krateo.io/v1alpha1
kind: CompositionDefinition
metadata:
  name: openstack-neutron-operator-kog
  namespace: krateo-system
spec:
  chart:
    url: oci://ghcr.io/krateo-blueprints/charts/openstack-neutron-operator-kog
    version: "0.4.1"
```

In the repository `spec.chart.version` is the `CHART_VERSION` placeholder. The release workflow
stamps it from the git tag and ships the stamped file inside the chart package; apply that one
(`helm pull oci://ghcr.io/krateo-blueprints/charts/openstack-neutron-operator-kog --version X.Y.Z --untar`).

| Field | Type | Description |
|-------|------|-------------|
| `apiVersion` | string | `core.krateo.io/v1alpha1` — the Krateo CompositionDefinition CRD. |
| `kind` | string | `CompositionDefinition`. |
| `metadata.name` | string | Name of the definition; drives the generated Composition Kind. |
| `metadata.namespace` | string | Namespace the definition (and its Composition) live in. |
| `spec.chart.url` | string | OCI reference to the published chart artifact. |
| `spec.chart.version` | string | Chart version to install (matches `Chart.yaml` `version`). |

### The generated Composition CR

Applying the CompositionDefinition makes Krateo generate a Composition CRD via `crdgen`:

- **group** = `composition.krateo.io`
- **version** = chart version `0.7.0` → `v0-7-0`
- **Kind** = PascalCase of the definition name (hyphens removed):
  `openstack-neutron-operator-kog` → `OpenstackNeutronOperatorKog`

So the Composition CR is `composition.krateo.io/v0-7-0`, Kind `OpenstackNeutronOperatorKog`. Its
`spec` mirrors the chart values (see [configuration.md](configuration.md)); see
[`examples/neutron-operator/composition.yaml`](../examples/neutron-operator/composition.yaml) for a complete instance. Creating this CR
installs the operator layer (auth-bridge + RestDefinitions); it does not create any Neutron object.

## Generated Neutron CRDs

Each enabled `restdefinitions.<resource>` block ([configuration.md](configuration.md)) drives one
`RestDefinition` ([`chart/templates/rd-*.yaml`](../chart/templates)), from which `oasgen-provider`
generates a CRD plus a companion `<Kind>Configuration` CRD.

All Kinds share the API group **`network.openstack.krateo.io`**. The Neutron Kinds are served at version
**`v2-0`**: oasgen-provider derives it from each OAS document's `info.version` (`"2.0"`), lowercased with
every run of non-alphanumerics turned into `-` and a `v` prefixed. The `<Kind>Configuration` CRDs are always
`v1alpha1`. Until 0.1.2 these docs and the samples said `v1alpha1` for the Neutron Kinds, which the apiserver
rejects with "no matches for kind".

| Kind | Neutron API | Verbs | Envelope key |
|------|-------------|-------|--------------|
| `NeutronNetwork` | `/v2.0/networks` | create / get / update / delete | `network` |
| `NeutronSubnet` | `/v2.0/subnets` | create / get / update / delete | `subnet` |
| `NeutronRouter` | `/v2.0/routers` | create / get / update / delete | `router` |
| `NeutronRouterInterface` | `/v2.0/routers/{router_id}/add_router_interface` · `remove_router_interface` | create / findby / delete (immutable) | none — flat `spec.router_id` + `spec.subnet_id` |
| `NeutronPort` | `/v2.0/ports` | create / get / update / delete | `port` |
| `NeutronSecurityGroup` | `/v2.0/security-groups` | create / get / update / delete | `security_group` |
| `NeutronSecurityGroupRule` | `/v2.0/security-group-rules` | create / get / delete (immutable) | `security_group_rule` |
| `NeutronFloatingIP` | `/v2.0/floatingips` | create / get / update / delete | `floatingip` |
| `NeutronNetworkTags` | `/v2.0/networks/{network_id}/tags` | create / get / update / delete | none — flat `spec.network_id` + `spec.tags` |
| `NeutronSubnetTags` | `/v2.0/subnets/{subnet_id}/tags` | create / get / update / delete | none — flat `spec.subnet_id` + `spec.tags` |
| `NeutronRouterTags` | `/v2.0/routers/{router_id}/tags` | create / get / update / delete | none — flat `spec.router_id` + `spec.tags` |

### Request identifier

Every kind has one optional field outside the envelope, `spec.X-Openstack-Request-Id`: `req-` followed by a UUID.
It is sent as the header of the same name with the calls that create, change and delete the resource, and OpenStack
records it as the global request id next to its own, so those calls can be found in its logs. The periodic reads do
not carry it. Anyone who may write the object can put any identifier in it: it is a label for finding records, not a
proof of who asked.

Set it when the object is created. Adding or changing it later is not applied, and an object whose update compares
only the fields that can be changed (`compareScope: updatable`) then reports `Ready=False` until the change is taken
back.

### Envelope-shaped spec and status

Neutron wraps payloads in a single-key envelope, and the CR mirrors that. For `NeutronNetwork`:

- `spec.network.*` — the desired Neutron `network` fields (e.g. `name`, `admin_state_up`, `shared`,
  `router:external`, `provider:network_type`, `provider:physical_network`, `provider:segmentation_id`,
  `description`, `port_security_enabled`).
- `spec.configurationRef` — reference to the `<Kind>Configuration` CR carrying the bearer token.
- `status.network.id` — the created object's UUID (used for cross-resource references).
- `status.network.status` — the Neutron object status.
- `status.network.router:external`, `status.network.provider:network_type`,
  `status.network.provider:physical_network`, `status.network.provider:segmentation_id` — what Neutron
  reports back for those attributes. Neutron omits the provider attributes for a non-admin token, and an
  absent field is skipped, so these stay empty rather than failing the reconcile.

### External (provider) networks

`NeutronNetwork` and `NeutronSubnet` can declare an OpenStack external network. The attribute names are
Neutron's own, colon included (Networking API v2.0, `POST` / `PUT /v2.0/networks`):

| `spec.network.` field | Type | Create | Update | Notes |
|---|---|---|---|---|
| `router:external` | boolean | yes | yes | Marks an external network. |
| `provider:network_type` | enum `flat` `vlan` `vxlan` `gre` `geneve` `local` | yes | **no** | Create-only. |
| `provider:physical_network` | string | yes | **no** | Create-only. Must be a bridge mapping the cloud knows (`flat`, `vlan`). |
| `provider:segmentation_id` | integer | yes | **no** | Create-only here (see below). VLAN id, or tunnel id. |

`NeutronSubnet` expresses the rest of an external segment with `spec.subnet.gateway_ip` (string) and
`spec.subnet.allocation_pools` (a list of `{start, end}`, both required). The example
[`chart/samples/external-network.yaml`](../chart/samples/external-network.yaml) declares a flat external
network and its subnet.

**Admin token.** `router:external` and the `provider:*` attributes are admin-only in Neutron's default
policy. The generated controller uses the token the auth-bridge injects, so a CR that sets any of them needs
the admin-scoped `clouds.yaml` in `authBridge.cloudsSecret`. With a member-scoped Secret Neutron answers 403
and the CR reports a failed reconcile.

**Colon-named properties.** A colon in a CRD property name needs no mapping. oasgen-provider 0.80.0 renders
`provider:network_type` into the generated CRD under that exact name, and the apiserver's own CRD validation
(`ValidateCustomResourceDefinition`, apiextensions-apiserver v0.35.1) accepts all eight generated CRDs.
rest-dynamic-controller builds the request body from `spec.network` as it is, so the same name is the CR
field, the CRD property and the key of the JSON sent to Neutron. In a `RestDefinition` field path write the
name bare (`network.provider:network_type`) or quoted (`network['provider:network_type']`); both parse to the
same key. `kubectl` JSONPath takes it bare or quoted too.

**Create-only, and what happens on drift.** Neutron's ML2 plugin refuses an update that changes
`provider:network_type` or `provider:physical_network` ("Plugin does not support updating the following
provider network attributes", `neutron/plugins/ml2/plugin.py` `_update_provider_network_attributes`, read at
`stable/2026.1`). A `provider:segmentation_id` update is possible only for a single-segment network, with a
mechanism driver that supports it and only while every port has an unbound or supported vif type, so this KOG
does not offer it as an updatable field. Accordingly the update body schema (`NetworkUpdateSpec`) leaves the
three out, and the RestDefinition declares `compareScope: updatable`, so they are not compared as drift. The
consequences:

- Editing one of the three on a CR whose network exists is refused; see
  [Create-only fields](#create-only-fields).
- Editing any other field sends a PUT without them: since oasgen-provider 1.1.0 the update body is cut down to
  what the update schema declares, nested fields included. Before that they rode along, and Neutron refused the
  PUT of a network with a `provider:segmentation_id`.

### Create-only fields

Neutron fixes some attributes when it creates a resource. A PUT that names one is refused as a whole, even with the
value it already has: 400 "Cannot update read-only attribute" (`allow_put: False` in neutron-lib
`neutron_lib/api/definitions/`, read at `stable/2026.1`).

| Kind | Create-only | Can be changed |
|---|---|---|
| `NeutronNetwork` | `provider:network_type`, `provider:physical_network`, `provider:segmentation_id` | `name`, `description`, `admin_state_up`, `shared`, `router:external`, `port_security_enabled` |
| `NeutronSubnet` | `network_id`, `cidr`, `ip_version` | `name`, `dns_nameservers`, `gateway_ip`, `allocation_pools`, `enable_dhcp` |
| `NeutronPort` | `network_id` | `name`, `admin_state_up`, `fixed_ips`, `security_groups`, `device_id`, `device_owner`; `mac_address` by default only for an admin or the network owner's manager role |
| `NeutronFloatingIP` | `floating_network_id` | `port_id`, `fixed_ip_address`, `description` |
| `NeutronRouter` | none | `name`, `description`, `admin_state_up`, `external_gateway_info` |
| `NeutronSecurityGroup` | none | `name`, `description` |
| `NeutronSecurityGroupRule`, `NeutronRouterInterface` | all | nothing: there is no update |

- The update sends only the fields that can be changed, and only those are compared as drift
  (`compareScope: updatable`).
- An edit to a create-only field is refused by the API server with a message that names the field and its present
  value, once the resource exists (`status.<envelope>.id` is set). Before that it is accepted, so that a create
  Neutron refused can be corrected. This needs Kubernetes >= 1.30; with `createOnlyPolicy.enabled: false` such an
  edit is accepted and changes nothing in OpenStack.
- `NeutronSecurityGroupRule` and `NeutronRouterInterface` have no such policy. An edit to one is accepted and nothing is
  sent; the object stays `Ready`, and for a rule its `Ready` condition then has the reason `UpdateNotDeclared`.
- **To take a value away, set it to empty.** A field removed from the spec is not sent, and Neutron keeps what it
  has: to remove a subnet's DNS servers write `dns_nameservers: []`.
  To release a floating IP from its port set `port_id` to `null` on the existing object, for instance with
  `kubectl patch --type=json -p '[{"op":"replace","path":"/spec/floatingip/port_id","value":null}]'`. A merge patch
  with `null` only removes the field.
- After an update the condition `UpdateBodyComplete` is `False` and names the create-only fields that were left out.
  That is expected and does not affect `Ready`.
- `hack/validate-create-only-fields.py` refuses a chart in which an update body declares a read-only attribute, a
  create-only field is compared as drift, or the policy does not guard exactly the create-only fields.

The `RestDefinition` declares the identifiers and the extra status fields exposed. For `NeutronNetwork`
([`chart/templates/rd-network.yaml`](../chart/templates/rd-network.yaml)):

```yaml
resource:
  kind: NeutronNetwork
  identifiers:
    - network.id
    - network.name
  additionalStatusFields:
    - network.id
    - network.status
  verbsDescription:
    - action: create
      method: POST
      path: /v2.0/networks
    - action: get
      method: GET
      path: /v2.0/networks/{id}
      requestFieldMapping:
        - inPath: id
          inCustomResource: status.network.id
    - action: update
      method: PUT
      path: /v2.0/networks/{id}
      requestFieldMapping:
        - inPath: id
          inCustomResource: status.network.id
    - action: delete
      method: DELETE
      path: /v2.0/networks/{id}
      requestFieldMapping:
        - inPath: id
          inCustomResource: status.network.id
```

`{id}` in the get/update/delete paths is resolved from `status.<envelope>.id`, so those verbs act on the
object created by the `POST`. Updates are `PUT` with a partial body (the Neutron convention).

### `NeutronRouterInterface` — a subnet attached to a router

Neutron has no router-interface resource with its own id. Attaching a subnet is a router **action**,
and so is detaching it:

| Verb | HTTP | Body |
|------|------|------|
| create | `PUT /v2.0/routers/{router_id}/add_router_interface` | `{"subnet_id": "<id>"}` |
| findby | `GET /v2.0/ports?device_id=<router_id>&fixed_ips=subnet_id%3D<subnet_id>` | — |
| delete | `PUT /v2.0/routers/{router_id}/remove_router_interface` | `{"subnet_id": "<id>"}` |

These payloads are **not** envelope-wrapped, so the CR is flat:

```yaml
apiVersion: network.openstack.krateo.io/v2-0
kind: NeutronRouterInterface
metadata:
  name: demo-router-demo-subnet
  namespace: krateo-system
spec:
  configurationRef:
    name: neutron-config-router-interface
    namespace: krateo-system
  router_id: "<a NeutronRouter's status.router.id>"
  subnet_id: "<a NeutronSubnet's status.subnet.id>"
```

**Why a findby, and why it has to match.** A second `add_router_interface` for the same subnet is a
permanent `400 Router already has a port on subnet <id>` (`neutron/db/l3_db.py`,
`_check_for_dup_router_subnets`). So the controller must recognise an attachment that already exists,
or every reconcile after the first would re-fire the create and fail forever. What an attach leaves
behind is a **port**: `device_id` is the router, one of its `fixed_ips` is on the subnet, and
`device_owner` is one of `network:router_interface`, `network:router_interface_distributed` (DVR) or
`network:ha_router_replicated_interface` (HA). The findby lists exactly those ports:

- **subnet** — matched by Neutron's own `fixed_ips=subnet_id=<id>` list filter. It cannot be matched
  client-side: rest-dynamic-controller's identifier matcher walks maps only, so no identifier can reach
  into the `fixed_ips` array, and an IPv6 interface port can carry several subnets at once.
- **router** — matched client-side. A `responseTransform` keeps `device_id` only on a router-interface
  port (the gateway, DVR centralized-SNAT and HA-network ports share the router's `device_id`), a
  response `fieldMapping` lifts it to `router_id`, and `identifiersMatchPolicy: AND` requires it to equal
  `spec.router_id`.

Both steps run before the comparison: findby normalizes each listed port and only then matches it.

This uses RestDefinition features (`itemsPath`, a findby `responseTransform`, response-direction
`fieldMapping`, `identifiersMatchPolicy`) present in oasgen-provider 0.52.0 and 0.54.1, the versions
this KOG fleet pins. oasgen-provider may log generation warnings for this Kind — `router_id` absent
from the raw findby item, and create/findby response shapes that differ — both expected: the matcher
sees the item after normalization, and an attach response is not a port.

Status after an attach:

| Field | From |
|-------|------|
| `status.router_id` | the port's `device_id` |
| `status.port_id` | the port's `id` (the router's port on the subnet) |
| `status.network_id` | the port's `network_id` |
| `status.device_owner` | which router-interface flavour (plain, DVR, HA) |
| `status.fixed_ips` | the router's address(es) on the network — the subnet's `gateway_ip` |
| `status.port_status` | the port's `status`, e.g. `ACTIVE` / `DOWN` |

Detaching with `remove_router_interface` answers `404` when the router, the subnet or the attachment
is already gone; the controller treats a `404` on delete as success. A `409` (a floating IP or an
extra route still uses the subnet) is retried until the blocker is removed.

### Native tags

`NeutronNetworkTags`, `NeutronSubnetTags` and `NeutronRouterTags` put real Neutron tags on a network, subnet
or router: the strings show up in `openstack network show`, in the resource's `tags` attribute and in
Neutron's `?tags=`, `?tags-any=`, `?not-tags=` filters.

```yaml
apiVersion: network.openstack.krateo.io/v2-0
kind: NeutronNetworkTags
metadata:
  name: "<demo-net id>"   # must equal spec.network_id: see "One CR per resource" below
  namespace: krateo-system
spec:
  configurationRef:
    name: neutron-config-network-tags
    namespace: krateo-system
  network_id: "<demo-net id from NeutronNetwork status.network.id>"
  tags:
    - env=prod
    - team=blue
```

| Verb | Call | Body |
|------|------|------|
| get | `GET /v2.0/networks/{network_id}/tags` | — |
| create, update | `PUT /v2.0/networks/{network_id}/tags` | `{"tags": ["env=prod", "team=blue"]}` |
| delete | `DELETE /v2.0/networks/{network_id}/tags` | — |

- **Why a kind of its own.** Neutron does not take `tags` in a network's, subnet's or router's own `PUT` body,
  and does not take it in the `POST` body either: at `stable/2026.1` `neutron/extensions/tagging.py` declares
  the attribute `allow_post: False, allow_put: False` for every taggable resource except ports
  (`TAG_ATTRIBUTE_MAP`, `TAG_ATTRIBUTE_MAP_PORTS`). The tag set is written only through the sub-resource, which
  replaces the whole set. The existing `NeutronNetwork`, `NeutronSubnet` and `NeutronRouter` kinds are
  unchanged.
- **The CR owns the whole set.** `PUT` replaces, so a tag added by hand is removed on the next reconcile, a
  removed one is put back, and a changed value is restored. Deleting the CR removes every tag of the resource.
- **One CR per resource, by construction.** Two CRs for one resource would overwrite each other's set on every
  resync, and deleting either would clear the tags the other wants. The chart therefore ships a
  `ValidatingAdmissionPolicy` and binding per tag kind (`templates/vap-tag-kinds.yaml`) that, on CREATE and
  UPDATE, requires **`metadata.name` to equal `spec.<resource>_id`** and makes the id **immutable**. Neutron ids
  are lowercase UUIDs, which are valid object names, so a second CR for the same resource in the same
  namespace is an `AlreadyExists`, and a CR cannot be re-pointed. The refusal names the rule. It needs
  **Kubernetes >= 1.30** (`ValidatingAdmissionPolicy` is GA there); set `tagUniquenessPolicy.enabled: false`
  on an older cluster, which turns the guard off.
  **The remaining gap:** the name is unique per namespace, so two CRs in *different* namespaces can still
  target one resource. A CR's `spec.configurationRef` names its Configuration, namespace included, so the
  Configuration does not tie a CR to a namespace and nothing limits this by itself. Set
  `tagUniquenessPolicy.namespace` to admit tag CRs in that one namespace only, which closes it; the default
  (empty) does not. Nothing here stops someone from changing a tag set by hand in OpenStack, which the CR
  restores on the next resync.
- **Order is not drift.** `spec.tags` is declared `uniqueItems: true`, which the generated CRD turns into a
  set and which the controller compares as a set (oasgen-provider >= 0.62.0). A duplicate is refused at
  admission.
- **`tags` is required and non-empty** (`minItems: 1`, at most 50 of at most 255 characters, Neutron's own
  limits). An empty set reads as absent, which is how a set emptied out of band is seen and recreated, and
  how a deleted CR is seen to be gone. To have no tags, do not create the CR.
- **Order of creation.** `spec.<resource>_id` is the parent's id. Take it from the parent's status
  (`status.network.id`, `status.subnet.id`, `status.router.id`); while the parent does not exist the call is a
  404 and the CR waits.
- **Other resources.** Ports, security groups and floating IPs are taggable in Neutron too and have no tag
  kind yet.

### One tag: `NeutronTag`

`NeutronTag` sets ONE tag on ONE resource through Neutron's single-tag endpoints, and never touches another tag:

```yaml
apiVersion: network.openstack.krateo.io/v2-0
kind: NeutronTag
metadata:
  name: demo-net-tag-3f2a9c41d0     # any name; a hash of the tag keeps it valid and short
  namespace: krateo-system
spec:
  configurationRef: { name: neutron-config-tag, namespace: krateo-system }
  resource_type: networks           # networks, subnets, ports, routers, security-groups, floatingips, subnetpools, trunks
  resource_id: "<demo-net id>"      # e.g. the NeutronNetwork's status.network.id
  tag: "cost-center=cc-1042"        # letters, digits and -_.:= ; 1-255 characters; not "." or ".."
```

| Verb | Call |
|------|------|
| get | `GET /v2.0/{resource_type}?id={resource_id}&tags={tag}`: the list, filtered by id and tag; an empty list is absent (tag not set, or resource gone) |
| create | `PUT /v2.0/{resource_type}/{resource_id}/tags/{tag}`: 201 |
| delete | `DELETE` the same: 204. When the resource is already gone it answers 500; the controller then checks through the get, which reads absent, and the CR finishes deleting |

**Why the get is a list.** Neutron documents `GET .../tags/{tag}` as 204 or 404, but once the resource itself is
deleted it answers **500** to every `.../tags` call (GET, PUT and DELETE): `neutron/extensions/tagging.py` looks up
the policy action for a resource type it could not find, a `KeyError`. Measured on Neutron 2026.1 on 2026-12-24,
and present on master; reported upstream as [Neutron bug 2194082](https://bugs.launchpad.net/neutron/+bug/2194082). Observing through that call, a CR whose resource was deleted first could never finish
deleting. The filtered list answers 200 in both cases.

- **All three fields are immutable.** There is no update: the tag is its whole content. A changed value is a new tag,
  so it is a new CR, and the old CR is deleted, in no guaranteed order. Neutron allows at most 50 tags per
  resource: if the new tag cannot be set, the old one is still removed, so **for that time the resource carries
  neither value**, and the new CR stays not Ready (the composition with it) until the tag can be set.
- **Accepted characters.** `spec.tag` is the last segment of the URL path and a query value of the get, so it
  accepts letters, digits and `-_.:=` only (Neutron itself accepts any string). It never accepts `,`, which the
  list filter splits on, or `.` and `..`, which an HTTP client resolves as dot segments and which would address
  the resource itself. Every Kubernetes label value fits. `spec.resource_id` accepts letters, digits and `-`.
- **Drift.** A tag removed by hand is put back at the next resync.
- **A tag that existed before the CR.** If someone had already set exactly this tag, the CR takes it over, and
  deleting the CR removes it, including a tag that predates it.
- **Who owns what.** A `NeutronTag` owns its one tag. A `Neutron<Resource>Tags` CR owns the whole set of its
  resource and removes every tag it does not list, including tags a `NeutronTag` set: never use both on one
  resource.
- There is no status field: Neutron's answer has no body, so the state is in the conditions.

Measured against a stateful stand-in of Neutron's tag API at the oasgen-provider version the live platform runs:
`hack/tag-standin/run.sh`, run by `.github/workflows/tag-standin.yaml`.

### `<Kind>Configuration` CRDs

For every generated Kind, `oasgen-provider` also generates a `<Kind>Configuration` CRD (e.g.
`NeutronNetworkConfiguration`) carrying the authentication reference:

```yaml
apiVersion: network.openstack.krateo.io/v1alpha1
kind: NeutronNetworkConfiguration
metadata:
  name: neutron-config
  namespace: krateo-system
spec:
  authentication:
    bearer:
      tokenRef:
        name: neutron-token
        namespace: krateo-system
        key: token
```

The bearer token is the caller's token of the auth-bridge, not a Keystone token ([configuration.md](configuration.md)). Create one
Configuration per Kind you use and reference it from the CR's `spec.configurationRef`.

### Immutability

`NeutronSecurityGroupRule` has **no update verb** — its `RestDefinition`
([`chart/templates/rd-security-group-rule.yaml`](../chart/templates/rd-security-group-rule.yaml))
declares only create / get / delete. To change a rule, delete and recreate the CR.

`NeutronRouterInterface` has no update verb either: `spec.router_id` and `spec.subnet_id` are the
identity of the attachment. Editing either on a live CR attaches the new pair and leaves the old one
attached, so delete the CR (which detaches) and create a new one.

### A 409 on create: which ones are retried

None of these kinds but `NeutronRouterInterface` declares a `findby`, so after a create the controller
cannot classify, it cannot check whether the object exists, and the CR stays unresolved (see
[usage.md](usage.md), "Notes and constraints"). For the most frequent real refusal, a full quota, Neutron
answers 409, and a 409 is ambiguous by default because some vendors answer it *because* the object now
exists. Each create verb therefore declares `conflictNotCreated`: when the 409 body's `NeutronError.type`
(Neutron's exception class name) is one of these exact values, nothing was stored and the create is retried.

| Kind | `NeutronError.type` values that mean "not created" |
|------|---------------------------------------------------|
| subnet | `OverQuota`, `SubnetPoolQuotaExceeded`, `OverlappingAllocationPools`, `GatewayConflictWithAllocationPools`, `NetworkMTUSubnetConflict` |
| network, router, security group, security-group rule | `OverQuota` |
| port | `OverQuota`, `IpAddressGenerationFailure` |
| floating IP | `OverQuota`, `IpAddressGenerationFailure` |

The names are neutron-lib's and Neutron's own exception classes. **An "it exists" 409 is never listed.**
`SecurityGroupRuleExists` is a 409 that means an identical rule already exists, possibly from this CR's own
earlier attempt; listing it would retry the create over that rule. **Nor is an `*InUse` type that names an
identity the CR sets**: `IpAddressInUse` and `MacAddressInUse` (a port with a fixed address), `VlanIdInUse`,
`TunnelIdInUse` and `FlatNetworkInUse` (a provider network). If an earlier create of the same CR was stored and
its answer lost, our own object can be what holds that address or segment. "Not created, retry" would hide that
it exists, and the retry could never succeed. The listed values are capacity refusals and checks within the
request itself, which name no other object. Any 409 not in the table, and every 5xx, stays ambiguous as before.

**One case needs a check by hand.** A capacity refusal can also be caused by our own earlier create of the same
CR, if that create was stored, its answer was lost, and the CR's unresolved state was then cleared by hand without
first deleting the lost object in Neutron, as the CR's message asks. Our lost object then holds the last quota
slot or the last free address. The create is retried and refused again on every reconcile while the capacity
stays full. Once a slot is freed, the retry succeeds, and there are two objects: the lost one, unmanaged and still
billed, and the new one. The CR does not show which refusal it was: its condition says only
`create failed: ... unexpected status: 409`, without the `NeutronError.type`, so look up the reason in Neutron
(its quota usage, or its server log). So if a CR keeps failing with a 409 after an unresolved create was cleared,
look in Neutron for an object with the CR's name before freeing capacity, and delete the lost one there. The lint workflow refuses a render that lists an "it exists" type, with a planted
control.

`conflictNotCreated` needs oasgen-provider 1.6.0 or later. An older provider's RestDefinition schema does not
have the field, so it has no effect there and a 409 stays ambiguous.

### Status fields that never fill in

`NeutronSubnet`, `NeutronSecurityGroup` and `NeutronSecurityGroupRule` list `<envelope>.status` in
`additionalStatusFields`, but Neutron's subnet, security-group and security-group-rule objects have no
`status` attribute (`neutron/db/db_base_plugin_common.py` `_make_subnet_dict`,
`neutron/db/securitygroups_db.py` `_make_security_group_dict` / `_make_security_group_rule_dict`; the
api-ref lists none). rest-dynamic-controller skips an absent field without a log, so those columns are
always empty — it does not mean Neutron has not filled them in yet.

They are not removed because oasgen-provider's RestDefinition CRD makes `additionalStatusFields`
**append-only** (a CEL transition rule): dropping an entry that already shipped would make `helm upgrade`
fail on every existing install. The `status-fields` CI job
([`hack/validate-status-fields.py`](../hack/validate-status-fields.py)) now fails any RestDefinition
whose status field is not in its observe response schema, and allowlists exactly these three.

### Cross-resource references

Dependent fields take an OpenStack UUID, read from the referenced CR's `status.<envelope>.id`:

| Field | Value |
|-------|-------|
| `NeutronSubnet.spec.subnet.network_id` | a `NeutronNetwork`'s `status.network.id` |
| `NeutronPort.spec.port.network_id` | a `NeutronNetwork`'s `status.network.id` |
| `NeutronSecurityGroupRule.spec.security_group_rule.security_group_id` | a `NeutronSecurityGroup`'s `status.security_group.id` |
| `NeutronRouterInterface.spec.router_id` | a `NeutronRouter`'s `status.router.id` |
| `NeutronRouterInterface.spec.subnet_id` | a `NeutronSubnet`'s `status.subnet.id` |

See [usage.md](usage.md) for how to read and wire these.
