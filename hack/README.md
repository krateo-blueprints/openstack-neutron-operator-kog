# hack/

CI gates and helpers. `.github/workflows/lint.yaml` runs the gating ones on every pull request.

## validate-findby-identifiers.py

This gate refuses a findby that cannot match or cannot run. It also reports, for every kind with a
create and a get addressable from required spec fields, whether that get can tell
"not yet created" from "created". If it can't, the create never runs. Its assumptions are in the
script's docstring; the repository's minimum oasgen-provider is read from the top-level README.

A declaration counts as evidence only when rest-dynamic-controller **acts** on it. Each one, with the
code that consumes it (oasgen-provider tag 0.80.0, `go/rest-dynamic-controller` unless noted; the
standalone rest-dynamic-controller repository stops at 0.20.0):

| Declaration on the get verb | Verdict | Consumed at |
|---|---|---|
| `notFoundBody` | passes (functional) | `internal/controllers/restResources.go:663`, helpers `existence.go:139-150`; declared in oasgen-provider `apis/restdefinitions/v1alpha1/types.go:777` |
| `notFoundCodes` | passes (functional) | `internal/tools/client/restclient.go:371-376`, which remaps to a not-found error; declared in `types.go:764` |
| a `404` in the OAS responses | **not evidence** | absence comes from the wire status, `internal/tools/client/validators.go:148-150`. Declared responses only build the 2xx success set (`clienttools.go:75-88`, `restclient.go:389,399`) |
| `tolerateCodes` with 404 | **WARNING** | `restclient.go:381-383` turns it into an empty success, read as exists and up to date (`restResources.go:681-700`), so a deletion is masked |
| annotation `kog.openstack.krateo.io/get-absent-evidence` | passes as **asserted, with evidence**; an empty value is refused | the gate itself, which reads the vendor citation you write there |

### What the evidence annotation is, and is not

`get-absent-evidence` is **an author's citation**. The gate checks that it is present and well formed,
never that it is true, and it can go stale when the vendor refactors. So:
- **Name the tag** the citation was read at, such as `keystone stable/2026.1 keystone/api/projects.py
  L396-417`, so it can be re-checked. A value with no tag-shaped token (a `stable/<series>`, a version
  like `2026.1` or `29.1.1`, or a commit hash) is refused.
- **Re-verification is a periodic human or scheduled task**, never a network fetch inside the gate. A
  gate that fetched vendor source would fail closed on a network blip, and pass on a 404 page.

### The oasgen-provider minimum: one floor, optional exclusions

The top-level README holds exactly one declaration:

    oasgen-provider >= X.Y.Z [except A.B.C, D.E.F]

- **The floor is a floor:** any version at or above it is supported, never an equality, so a repository
  pinned to exactly one version keeps being screened when its pin moves. The floor must be at least
  0.52.0 (oasgen-provider #421), the version the reachability verdicts assume.
- **`except` lists versions inside the range that are known broken for this repository.** For example,
  nova-kog's apiKey documents break on 0.53.0 and 0.54.0, so its honest declaration is
  `oasgen-provider >= 0.52.0 except 0.53.0, 0.54.0`. The exclusions don't change the reachability
  verdicts, since every allowed version is still at least 0.52.0. The gate prints them.
- **Refused:** no declaration, more than one, a floor below 0.52.0, an exclusion at or below the floor
  (it excludes nothing), and a duplicate exclusion.

## validate-kept-configmaps.py

Refuses a kind added after 0.4.1 whose OpenAPI ConfigMap lacks `helm.sh/resource-policy: keep`. Going back to a
chart without the kind would remove that ConfigMap, and the objects still there could never finish deleting. The
kinds 0.4.1 already had are listed in the script (`BASELINE`); a new kind gets the annotation, never a line there.
It switches every kind on, and plants its own faults: the annotation missing, the value `Keep`, a new kind without it.

## validate-create-only-fields.py

A property the create body declares and the update body does not is create-only (`NeutronNetwork`'s
`provider:*` attributes). Under the default `compareScope: fullSpec` an edit to one reads as drift forever:
the update cannot carry it, so the same difference is found on every reconcile. The gate refuses such a
RestDefinition unless it declares `compareScope: updatable` (rest-dynamic-controller
`internal/tools/client/clienttools.go` `UpdatableBodyPaths`; the option exists at the 0.52.0 floor). It
self-tests by mutating a RestDefinition with and without the declaration, and refuses to pass when no
RestDefinition has a create-only field to test against.

It also refuses an update body that declares an attribute Neutron marks `allow_put: False` (`READ_ONLY` in the
script, from neutron-lib): Neutron answers 400 to the whole PUT, so no edit of that kind would ever arrive. And it
requires, for each kind with create-only fields, a policy that refuses an edit to exactly those fields
(`chart/templates/vap-create-only.yaml`).

## validate-tag-kinds.py

A tag-set kind (`NeutronNetworkTags`, `NeutronSubnetTags`, `NeutronRouterTags`) detects drift through three
declarations whose loss no render, CRD or install notices: `uniqueItems: true` on the tags array of the update
body (rest-dynamic-controller compares such an array as a set, oasgen-provider >= 0.62.0; without it Neutron's
unstable order reads as drift on every resync), a `notFoundBody` on the get verb (`GET .../tags` answers 200 with
an empty set, so without it a deleted CR never reads as gone and `create` is unreachable), and the path
parameter mapped from `spec.<param>` on every verb. It also requires `minItems: 1`, because an empty set is what
the predicate calls absent. It self-tests with one mutation per rule, each of which it must refuse, and fails
when no tag kind is rendered. The behaviour itself is measured in `tests/oasgen-generator/`, against an
oasgen-provider checkout.

## Other gates

- `validate-status-fields.py`: every identifier and additionalStatusField resolves in its observe response.
- `validate-caller-token.py`: the caller's token is required unless an explicit `false` switches it off, its Secret is made without a value
  in the render, by a Job that may only create. Plants its own faults.
- `test-auth-bridge.py`: runs `chart/scripts/openstack-auth-proxy.py` in front of a fake Keystone, with
  clouds.yaml and with an openrc Secret directory. Readiness does not depend on Keystone, a rotated
  credential is picked up without a restart, and rejected credentials are retried once per
  `CREDENTIAL_RETRY_SECONDS`, never on every request. Also the caller's token, and
  paths and bodies no controller sends. Needs openstacksdk.
- `release-preflight`: run by the org release-preflight workflow with the tag; `validate-example-versions.py` is what it checks.
