# Generator and controller measurements: no cluster required

Two Go test files that run **inside an oasgen-provider checkout**, because the packages they exercise are
`internal/`. Both read the chart's own rendered output, so they test the bytes that ship, not a transcription.

| File | Copy into | Question |
|------|-----------|----------|
| `neutron_tags_spec_test.go` | `go/oasgen-provider/internal/tools/oas2jsonschema/` | Do the `Neutron*Tags` kinds reach the generated schema with `spec.<param>`, `spec.tags` (set, 1..50, items 1..255) and `status.tags`? |
| `neutron_tags_policy_test.go` | `go/oasgen-provider/internal/tools/oas2jsonschema/` | Do the rendered `ValidatingAdmissionPolicy` expressions (read from the render, evaluated by cel-go) admit `name == id`, refuse any other name with a message naming the rule, refuse an id change on UPDATE, and refuse a foreign namespace when one is configured? |
| `neutron_tags_crd_names_test.go` | `go/oasgen-provider/internal/tools/render/` | Does each policy's `matchConstraints` name exactly the group and plural of the CRD `render.CRDs` generates, and an `apiVersions` of `*` or the served version? Controls: the singular, another group and an unserved version are refused. |
| `neutron_tags_drift_test.go` | `go/rest-dynamic-controller/internal/controllers/` | Does the real controller detect each kind of tag drift, send the right `PUT`, and see a deleted set as gone? |

## Run

```sh
git clone https://github.com/krateo-platformops/oasgen-provider.git /tmp/ogp
cd /tmp/ogp && git worktree add --detach /tmp/ogp-1.0.0 1.0.0

# the chart's render (CHART_VERSION is a placeholder the release stamps)
cp -r chart /tmp/chart && sed -i "s/CHART_VERSION/0.0.0-ci/g" /tmp/chart/Chart.yaml
helm template t /tmp/chart > /tmp/render.yaml

cp tests/oasgen-generator/neutron_tags_spec_test.go  /tmp/ogp-1.0.0/go/oasgen-provider/internal/tools/oas2jsonschema/
cp tests/oasgen-generator/neutron_tags_drift_test.go /tmp/ogp-1.0.0/go/rest-dynamic-controller/internal/controllers/
export NEUTRON_RENDER=/tmp/render.yaml
(cd /tmp/ogp-1.0.0/go/oasgen-provider && go test ./internal/tools/oas2jsonschema/ -run TestNeutronTagsSpec -v)
(cd /tmp/ogp-1.0.0/go/rest-dynamic-controller && go test ./internal/controllers/ -run TestNeutronTags -v)
```

The policy test also reads `NEUTRON_RENDER_NS` (render with `--set tagUniquenessPolicy.namespace=krateo-system`)
and `NEUTRON_RENDER_OFF` (`--set tagUniquenessPolicy.enabled=false`, which must render no policy), and runs
with `-run TestNeutronTagsPolicy` from the `oas2jsonschema` directory. An unset variable fails the test as VOID;
it never passes on no input. The policy test evaluates CEL only: that an API server admits and enforces the
policy, and returns AlreadyExists for a second same-named CR, is Kubernetes behaviour this does not exercise.

## What the stub is, and is not

The drift test replaces Neutron with a small HTTP stub that follows `neutron/extensions/tagging.py` at
`stable/2026.1`: `GET .../tags` is `200 {"tags": [...]}` (empty included) for an existing resource and 404 for an
unknown one, `PUT .../tags` replaces the set, `DELETE .../tags` clears it. It listens on a non-loopback address,
because the controller's host policy refuses loopback unconditionally. It does not model Keystone, Neutron policy
or the auth-bridge, and whether a real Neutron answers as the stub does is not established here.

## Controls

Each arm that asserts a behaviour has a sibling that removes the one declaration responsible and demands the
verdict move: without `uniqueItems: true` a reordered set reads as drift; without the get's `notFoundBody` an
emptied set reads as present; with the create and update verbs removed `spec.tags` disappears from the schema.
