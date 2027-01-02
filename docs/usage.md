---
type: Usage
title: openstack-neutron-operator-kog — usage
description: How to install the blueprint (chart or Composition), supply the admin clouds.yaml Secret, apply Neutron CRs, wire cross-resource UUID references, and verify the objects in Horizon.
resource: oci://ghcr.io/krateo-blueprints/charts/openstack-neutron-operator-kog
tags: [kog, openstack, neutron, install, composition, usage]
timestamp: 2026-11-18T00:00:00Z
---

# Usage

This blueprint installs the **operator layer** — the auth-bridge proxy plus one
`RestDefinition` (and generated CRD) per Neutron resource. Once installed, you apply
`Neutron*` custom resources to create real Neutron objects.

For a full click-through with screenshots, see [quickstart.md](quickstart.md).

## Prerequisites

- A Kubernetes cluster with the Krateo KOG provider (`oasgen-provider`) installed:

  ```bash
  helm repo add krateo https://charts.krateo.io && helm repo update
  helm upgrade --install oasgen-provider krateo/oasgen-provider -n krateo-system --create-namespace
  ```

- Network reachability from the cluster to your OpenStack Neutron / Keystone endpoints.
- An admin `clouds.yaml` for your OpenStack cloud.

## 1. Supply the admin `clouds.yaml`

The auth-bridge authenticates with a `clouds.yaml` provided in a Secret. The Secret name defaults to
`neutron-clouds` (see `authBridge.cloudsSecret`):

```bash
kubectl -n krateo-system create secret generic neutron-clouds \
  --from-file=clouds.yaml=clouds.yaml
```

If your cluster already holds the admin credential as a Secret of `OS_*` variables (an OpenStack-Helm
"openrc" Secret, such as `keystone-keystone-admin`), name it in `authBridge.openrcSecret` instead and skip
the `clouds.yaml`. It must be in the release namespace. Either Secret is re-read while the auth-bridge
runs, so a rotated password is picked up without a restart.

## 2. Install the operator

### Option A — the chart directly

```bash
helm upgrade --install neutron-kog \
  oci://ghcr.io/krateo-blueprints/charts/openstack-neutron-operator-kog \
  -n krateo-system --create-namespace \
  --set authBridge.osInterface=internal \
  --set authBridge.upstreamEndpoint=http://neutron-server.openstack.svc.cluster.local:9696 \
  --set authBridge.callerToken.secretName=neutron-token
```

Leave `authBridge.upstreamEndpoint` empty to let the proxy auto-discover the `network` endpoint from
the Keystone catalog; set it to pin an in-cluster address (avoids the public-DNS resolver trap).

`authBridge.osInterface` is required and has no default: `internal` here because the release runs inside the
OpenStack deployment; use `public` from anywhere else (a kind cluster, another cloud). Leaving it unset fails the
render with a message naming the key.

Wait for a RestDefinition to become Ready (that confirms `oasgen-provider` generated the CRD):

```bash
kubectl -n krateo-system wait restdefinition/neutron-kog-network \
  --for=condition=Ready --timeout=300s
```

### Option B — as a Krateo Composition

Register the chart as a Composition, then create the generated Composition CR:

```bash
kubectl apply -f compositiondefinition.yaml
kubectl apply -f examples/composition.yaml
```

The Composition CR's Kind is `OpenstackNeutronOperatorKog` (PascalCase of the CompositionDefinition
name) and its apiVersion is `composition.krateo.io/v0-7-0` (derived from chart version `0.7.0`; it changes
with every release). See
[examples.md](examples.md) and [api.md](api.md).

## 3. Create Neutron resources

Each Kind needs a `<Kind>Configuration` CR that references a token Secret. It is the caller's token of
the auth-bridge, not a Keystone token. The chart makes that Secret when it is installed with
`authBridge.callerToken.secretName: neutron-token`; see [configuration.md](configuration.md).

Apply the bundled samples ([`chart/samples/network-resources.yaml`](../chart/samples/network-resources.yaml)):

```bash
kubectl -n krateo-system apply -f chart/samples/network-resources.yaml
kubectl -n krateo-system get neutronnetworks.network.openstack.krateo.io -w
```

A minimal `NeutronNetwork`:

```yaml
apiVersion: network.openstack.krateo.io/v2-0
kind: NeutronNetwork
metadata:
  name: demo-net
  namespace: krateo-system
spec:
  configurationRef:
    name: neutron-config
    namespace: krateo-system
  network:
    name: demo-net
    admin_state_up: true
```

## 4. Wire cross-resource references (by UUID)

References between Neutron resources are by OpenStack UUID, not Kubernetes object name. Read the
created id from the referenced CR's status and set it on the dependent CR:

```bash
NETID=$(kubectl -n krateo-system get neutronnetwork demo-net -o jsonpath='{.status.network.id}')
```

Then set `NeutronSubnet.spec.subnet.network_id: "$NETID"`. Sequence dependent resources by hand, or
wire the whole chain with a Krateo Composition.

## 5. Verify

Check reconciliation status:

```bash
kubectl -n krateo-system get neutronnetwork demo-net -o jsonpath='{.status.network.id}{"\n"}'
```

The objects also appear in the OpenStack **Horizon** dashboard under **Network → Networks** and
**Network → Security Groups** — see [quickstart.md](quickstart.md) for screenshots.

## Notes and constraints

- **One namespace.** Keep the Secret, the Configuration CRs and the Neutron CRs in the same namespace
  used to install (default `krateo-system`).
- **Some fields cannot be changed after creation**, for example a subnet's `cidr`. An edit is refused and the
  message names the field; the list is in [api.md](api.md#create-only-fields).
- **Security-group rules are immutable.** To change a `NeutronSecurityGroupRule`, delete and recreate
  the CR.
- **Router interfaces are immutable.** `spec.router_id` and `spec.subnet_id` are the identity of a
  `NeutronRouterInterface`. Editing either on a live CR attaches the new pair and leaves the old one
  attached; delete the CR (which detaches) and create a new one instead.
- **Some status columns are always empty.** `status.subnet.status`, `status.security_group.status` and
  `status.security_group_rule.status` never fill in: Neutron's subnet, security-group and
  security-group-rule objects have no `status` attribute. They stay declared only because
  oasgen-provider makes `additionalStatusFields` append-only (see [api.md](api.md)).
- **Upgrade first, create objects of a new kind later.** Going back to a chart version that predates a
  kind (below 0.6.0 for `NeutronTag`, below 0.3.0 for the three tag-set kinds) removes that kind's
  RestDefinition. While objects of the kind exist, oasgen-provider refuses to remove the CRD, as
  Kubernetes would refuse to lose them, and the RestDefinition stays deleting until those objects are
  gone. Deleting them also removes their tags in Neutron. So take a new kind in two separate steps:
  first upgrade the chart and watch it, then create the first object of the new kind. Until that second
  step, going back is free. After it, roll forward rather than back.
- **A create whose outcome is unknown stays unresolved.** If Neutron answers a create with an error that
  does not prove the object was not created (a 5xx, or a 409 other than those listed in
  [api.md](api.md), "A 409 on create"), the controller does not retry blindly: it must first confirm whether the object exists.
  These kinds address an object only by the id Neutron returns, and none declares a `findby`, so that
  check cannot answer. The CR stays not Ready, and its message says what to do: look in Neutron for the
  object, delete it there if it exists, then remove the CR's `krateo.io/external-create-pending`
  annotation or delete the CR. A lookup by name is deliberately not declared: Neutron names are not
  unique, and rest-dynamic-controller also runs a `findby` on a new CR's first observe, so a name match
  would adopt, and later delete, someone else's object. `NeutronRouterInterface` is the exception: it
  declares a `findby`.
- **Toggle resources you do not need** via `restdefinitions.<resource>.enabled=false` (see
  [configuration.md](configuration.md)) — fewer CRDs, less surface.
