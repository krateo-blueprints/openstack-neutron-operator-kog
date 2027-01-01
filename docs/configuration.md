---
type: Configuration
title: openstack-neutron-operator-kog — configuration
description: The whole values surface of the chart — the per-resource RestDefinition toggles and the auth-bridge block (clouds Secret, endpoint discovery, image, resources) — plus the CompositionDefinition input mapping.
resource: oci://ghcr.io/krateo-blueprints/charts/openstack-neutron-operator-kog
tags: [kog, openstack, neutron, values, configuration, auth-bridge]
timestamp: 2026-11-18T00:00:00Z
---

# Configuration

All configuration is the chart's [`values.yaml`](../chart/values.yaml), typed by
[`values.schema.json`](../chart/values.schema.json). When installed as a Composition, the same values
are set under the Composition CR's `spec` (see [`examples/neutron-operator/composition.yaml`](../examples/neutron-operator/composition.yaml)).

## `restdefinitions` — per-resource toggles

One block per Neutron resource. Each controls whether the chart emits that resource's
`RestDefinition` (and therefore the generated CRD). The three keys are identical in shape across all
eight resources:

| Key | Type | Default | Meaning |
|-----|------|---------|---------|
| `enabled` | boolean | `true` | Generate the RestDefinition (and CRD) for this resource. Set `false` to skip it. |
| `resourceGroup` | string | `network.openstack.krateo.io` | Kubernetes API group for the generated CRD (GVK = `<resourceGroup>/v2-0`, the version oasgen-provider derives from the OAS `info.version` "2.0"; each `<Kind>Configuration` is `v1alpha1`). |
| `resourceKind` | string | `Neutron<Resource>` | Generated CRD Kind. Prefixed `Neutron*` to avoid the crdgen Kind-vs-envelope-property collision. |

**`tag.resourceGroup` is empty by default and then takes `network.resourceGroup`.** `tag` (NeutronTag) arrived
in 0.6.0, after installations that set every kind's group already existed. Upgrading one of them renders the
new chart once with the installation's OLD values, which name no group for `tag`. A fixed default put the kind
in `network.openstack.krateo.io` on that render, the group cannot change once the CRD is generated, and the
upgrade then failed on every retry (`ResourceGroup is immutable`). Following `network` gives it the
installation's own group from the first render. Set `tag.resourceGroup` only to put NeutronTag in a different
group from `network`, and do it on a fresh install: an installation that already went through the failed upgrade
still has the kind in the default group.

The resource blocks and their default Kinds:

| Block | Neutron API | Default `resourceKind` |
|-------|-------------|------------------------|
| `network` | `/v2.0/networks` | `NeutronNetwork` |
| `subnet` | `/v2.0/subnets` | `NeutronSubnet` |
| `router` | `/v2.0/routers` | `NeutronRouter` |
| `router_interface` | `/v2.0/routers/{router_id}/add_router_interface` · `remove_router_interface` | `NeutronRouterInterface` |
| `port` | `/v2.0/ports` | `NeutronPort` |
| `security_group` | `/v2.0/security-groups` | `NeutronSecurityGroup` |
| `security_group_rule` | `/v2.0/security-group-rules` | `NeutronSecurityGroupRule` |
| `floatingip` | `/v2.0/floatingips` | `NeutronFloatingIP` |
| `network_tags` | `/v2.0/networks/{network_id}/tags` | `NeutronNetworkTags` |
| `subnet_tags` | `/v2.0/subnets/{subnet_id}/tags` | `NeutronSubnetTags` |
| `router_tags` | `/v2.0/routers/{router_id}/tags` | `NeutronRouterTags` |

## `tagUniquenessPolicy`

| Value | Default | Meaning |
|-------|---------|---------|
| `tagUniquenessPolicy.enabled` | `true` | Render a `ValidatingAdmissionPolicy` and binding per enabled tag kind: `metadata.name` must equal `spec.<resource>_id`, and that id is immutable, so a resource has one owner of its tag set. Needs Kubernetes >= 1.30. |
| `tagUniquenessPolicy.namespace` | `""` | When set, tag CRs are admitted only in this namespace, which also stops one resource being tagged from two namespaces. |

## `createOnlyPolicy`

| Value | Default | Meaning |
|-------|---------|---------|
| `createOnlyPolicy.enabled` | `true` | Render a `ValidatingAdmissionPolicy` and binding for networks, subnets, ports and floating IPs: an edit to a field OpenStack fixes at creation is refused once the resource exists (see [api.md](api.md#create-only-fields)). Needs Kubernetes >= 1.30. |

Example — install only networks and subnets:

```yaml
restdefinitions:
  network:
    enabled: true
  subnet:
    enabled: true
  router:
    enabled: false
  router_interface:
    enabled: false
  port:
    enabled: false
  security_group:
    enabled: false
  security_group_rule:
    enabled: false
  floatingip:
    enabled: false
```

## `authBridge` — the Keystone-auth proxy

The stateless openstacksdk reverse proxy that fronts Neutron and injects a fresh `X-Auth-Token`. See
[overview.md](overview.md) for how it fits together.

| Key | Type | Default | Meaning |
|-----|------|---------|---------|
| `authBridge.enabled` | boolean | `true` | Deploy the auth-bridge. Disable only if you front Neutron with your own token-injecting proxy. |
| `authBridge.replicaCount` | integer | `1` | Proxy Deployment replicas. |
| `authBridge.cloudsSecret` | string | `neutron-clouds` | Name of the Secret holding the admin `clouds.yaml` (mounted at `/etc/openstack/clouds.yaml`). Unused when `openrcSecret` is set. |
| `authBridge.openrcSecret` | string | `""` | Name of a Secret of `OS_*` variables (an OpenStack-Helm "openrc" Secret such as `keystone-keystone-admin`) in the release namespace. When set it replaces `cloudsSecret`: the proxy mounts it at `/etc/openstack-openrc` and authenticates through openstacksdk's `envvars` cloud, so `osCloud` is not used. Either Secret is re-read while the proxy runs, so a rotated password needs no restart. |
| `authBridge.credentialRetrySeconds` | integer | `300` | Seconds before the proxy retries credentials Keystone rejected. Until the Secret changes or this passes, requests get `503` without reaching Keystone, so a stale password cannot lock the account. |
| `authBridge.osCloud` | string | `openstack` | The cloud entry in `clouds.yaml` to authenticate as (`OS_CLOUD`). |
| `authBridge.serviceType` | string | `network` | Keystone service type to discover (Neutron = `network`). |
| `authBridge.osInterface` | string | **required, no default** | Endpoint interface to use from the catalog (`public` / `internal` / `admin`). `internal` only where the OpenStack internal endpoints are reachable; `public` from anywhere else. The render fails if it is unset. |
| `authBridge.upstreamEndpoint` | string | `""` | Pin the Neutron endpoint (e.g. `http://neutron-server.openstack.svc.cluster.local:9696`). Empty = auto-discover from the Keystone catalog. |
| `authBridge.image.repository` | string | `quay.io/airshipit/openstack-client` | Image that ships `python3` + openstacksdk. |
| `authBridge.image.tag` | string | `2026.1-ubuntu_noble` | Image tag. |
| `authBridge.image.pullPolicy` | string | `IfNotPresent` | Image pull policy. |
| `authBridge.service.type` | string | `ClusterIP` | Proxy Service type. |
| `authBridge.service.port` | integer | `8080` | Proxy Service port (the RestDefinition `servers[0].url` targets this). |
| `authBridge.resources` | object | see below | Container resource requests/limits. |
| `authBridge.podAnnotations` | object | `{}` | Extra annotations on the proxy Pod. |
| `authBridge.nodeSelector` | object | `{}` | Pod nodeSelector. |
| `authBridge.tolerations` | array | `[]` | Pod tolerations. |
| `authBridge.affinity` | object | `{}` | Pod affinity. |

Default `authBridge.resources`:

```yaml
resources:
  requests:
    cpu: 20m
    memory: 64Mi
  limits:
    cpu: 500m
    memory: 256Mi
```

The in-cluster URL the generated controller hits is derived by the chart:
`http://<release>-auth-bridge.<namespace>.svc.cluster.local:<authBridge.service.port>`
(the `authBridgeUrl` helper in [`chart/templates/_helpers.tpl`](../chart/templates/_helpers.tpl)).

## `serviceAccount`

| Key | Type | Default | Meaning |
|-----|------|---------|---------|
| `serviceAccount.create` | boolean | `false` | Create a ServiceAccount for the auth-bridge. |
| `serviceAccount.name` | string | `""` | Name of the ServiceAccount to use (empty = default). |

## Naming overrides

| Key | Type | Default | Meaning |
|-----|------|---------|---------|
| `nameOverride` | string | `""` | Override the chart name portion of generated resource names. |
| `fullnameOverride` | string | `""` | Override the full resource name prefix. |

## Composition input mapping

When installed as a Composition, set the same values under the CR `spec`. The example
([`examples/neutron-operator/composition.yaml`](../examples/neutron-operator/composition.yaml)) sets `authBridge` (Secret, cloud,
`upstreamEndpoint`) and toggles individual `restdefinitions.<resource>.enabled`. The Composition's
Kind/apiVersion are generated by `crdgen` from the CompositionDefinition — see [api.md](api.md).
