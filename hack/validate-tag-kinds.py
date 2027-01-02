#!/usr/bin/env python3
"""Fail if a Neutron*Tags RestDefinition would not detect tag drift, or could never be deleted.

WHY THIS EXISTS. A tag-set kind (NeutronNetworkTags, NeutronSubnetTags, NeutronRouterTags) reconciles through
three declarations, and losing any one of them does not fail a render, a CRD or an install. It changes what
the controller concludes, silently:

  * `uniqueItems: true` on the tags array of the UPDATE body. rest-dynamic-controller compares an array so
    declared as a multiset (oasgen-provider 0.62.0, #617). Without it the array is compared positionally and
    Neutron, which returns tags in no stable order, reads as drift on every resync: a PUT, forever.
  * `notFoundBody` on the GET verb. GET .../tags answers 200 with an empty set for every existing resource,
    so without the predicate an emptied set reads as "exists, not up to date" and `create` is unreachable,
    and after the CR's own DELETE the set reads as "still there", so the CR never finishes deleting.
  * the same-named path parameter mapped from the spec on get, create, update and delete (a self-referential
    mapping, which is what keeps spec.<param> in the generated CRD).

WHAT IT CHECKS. For every rendered RestDefinition whose Kind ends in `Tags`: the four verbs exist on one
path ending `/tags`; the update body has a top-level `tags` array with `uniqueItems: true`, scalar items and
`minItems: 1` (an empty set is what notFoundBody calls absent, so an empty spec could never converge); the get
declares a notFoundBody; every verb maps its path parameter from `spec.<param>`.

It also requires the one-owner policy: each enabled tag kind has a ValidatingAdmissionPolicy that refuses a CR
whose metadata.name differs from spec.<resource>_id and makes that id immutable, and a Binding that Denies. Each
kind owns the WHOLE tag set, so two CRs for one resource overwrite each other on every resync and deleting either
clears the other's tags; naming the CR after the id turns a second CR into an AlreadyExists. Render with
tagUniquenessPolicy.enabled=false to skip it (clusters older than 1.30).

It self-tests first, one mutation per rule, each of which must be refused, and the unmutated copy must be
accepted. Exit 1 on a violation, a failed self-test, or when no tag kind was rendered at all (a gate with no
input must not pass).
"""
import copy
import subprocess
import sys

import yaml


def render(chart):
    proc = subprocess.run(
        ["helm", "template", "release", chart, "--namespace", "krateo-system",
         "--set", "authBridge.osInterface=public"],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr)
        raise SystemExit("FAIL: helm template %s failed -- nothing was checked" % chart)
    return [d for d in yaml.safe_load_all(proc.stdout) if d]


def resolve_ref(doc, node):
    seen = 0
    while isinstance(node, dict) and "$ref" in node:
        seen += 1
        if seen > 32:
            raise ValueError("$ref chain too deep")
        cur = doc
        for seg in node["$ref"][2:].split("/"):
            cur = cur[seg]
        node = cur
    return node


def body_schema(doc, method, path):
    op = (doc.get("paths", {}).get(path, {}) or {}).get(method.lower())
    if not op:
        return None
    content = (op.get("requestBody") or {}).get("content") or {}
    media = content.get("application/json")
    if not media:
        return None
    return resolve_ref(doc, media.get("schema") or {})


def check(rd, doc):
    """Return the list of violations for one RestDefinition and its OpenAPI document."""
    out = []
    res = rd["spec"]["resource"]
    verbs = {v["action"]: v for v in res.get("verbsDescription", [])}
    for a in ("create", "get", "update", "delete"):
        if a not in verbs:
            out.append("no %s verb" % a)
    if out:
        return out
    paths = {v["path"] for v in verbs.values()}
    if len(paths) != 1 or not next(iter(paths)).endswith("/tags"):
        out.append("verbs must share one path ending /tags, got %s" % sorted(paths))
        return out
    path = next(iter(paths))
    param = path.split("{")[1].split("}")[0]

    upd = verbs["update"]
    schema = body_schema(doc, upd["method"], upd["path"])
    tags = ((schema or {}).get("properties") or {}).get("tags")
    tags = resolve_ref(doc, tags) if tags else None
    if not tags or tags.get("type") != "array":
        out.append("update body has no top-level `tags` array")
    else:
        if tags.get("uniqueItems") is not True:
            out.append("update body `tags` lacks uniqueItems: true (compared positionally, reorder reads as drift)")
        items = resolve_ref(doc, tags.get("items") or {})
        if items.get("type") != "string":
            out.append("update body `tags` items are not strings")
        if not isinstance(tags.get("minItems"), int) or tags["minItems"] < 1:
            out.append("update body `tags` lacks minItems >= 1 (an empty set reads as absent, so it never converges)")
    if "tags" not in (schema or {}).get("required", []):
        out.append("update body does not require `tags`")

    nfb = verbs["get"].get("notFoundBody") or {}
    if not (nfb.get("inline") or nfb.get("ref")):
        out.append("get verb declares no notFoundBody (an emptied set reads as existing; delete never completes)")

    for name, v in verbs.items():
        maps = {m.get("inPath"): m.get("inCustomResource")
                for m in (v.get("requestFieldMapping") or []) + (v.get("fieldMapping") or [])}
        if maps.get(param) != "spec." + param:
            out.append("%s verb does not map {%s} from spec.%s (got %r)" % (name, param, param, maps.get(param)))
    return out


def owner_policy(docs, group, plural):
    """The ValidatingAdmissionPolicy that matches this tag kind, or None. The chart renders other policies too."""
    found = None
    for d in docs:
        if d.get("kind") != "ValidatingAdmissionPolicy":
            continue
        rules = d["spec"].get("matchConstraints", {}).get("resourceRules", [])
        # A policy that names a plural/group the CRD does not have is ADMITTED and matches nothing, so the
        # guard would be absent without an error. Match on the exact plural, not on "something like it".
        if any(r.get("apiGroups") == [group] and r.get("resources") == [plural] for r in rules):
            found = d
    return found


def check_policy(rd, docs):
    """Violations of the one-owner policy for one tag kind."""
    kind = rd["spec"]["resource"]["kind"]
    group = rd["spec"]["resourceGroup"]
    res = rd["spec"]["resource"]
    path = next(v["path"] for v in res["verbsDescription"] if v["action"] == "get")
    param = path.split("{")[1].split("}")[0]
    # The generated CRD's plural is flect.Pluralize(lower(kind)) (oasgen-provider internal/tools/plurals), which
    # leaves a kind already ending in "s" unchanged. Only that case is derivable here without the generator, and
    # it is the only one these kinds are in (measured against render.CRDs by
    # tests/oasgen-generator/neutron_tags_crd_names_test.go). Anything else is refused rather than guessed.
    lower = kind.lower()
    if not lower.endswith("s"):
        return ["kind %s does not end in 's', so its CRD plural cannot be derived offline; run "
                "tests/oasgen-generator/neutron_tags_crd_names_test.go and extend this rule" % kind]
    plural = lower
    pol = owner_policy(docs, group, plural)
    if pol is None:
        return ["no ValidatingAdmissionPolicy has apiGroups [%s] and resources [%s], the generated CRD's group and "
                "plural (one tag set needs one owner)" % (group, plural)]
    out = []
    for r in pol["spec"]["matchConstraints"]["resourceRules"]:
        if r.get("apiVersions") != ["*"]:
            out.append("policy apiVersions is %s, not [\"*\"]: it must match every served version" % r.get("apiVersions"))
    exprs = [v.get("expression", "") for v in pol["spec"].get("validations", [])]
    if "object.metadata.name == object.spec.%s" % param not in exprs:
        out.append("policy does not require metadata.name == spec.%s" % param)
    if not any("oldObject" in e and "spec.%s" % param in e for e in exprs):
        out.append("policy does not make spec.%s immutable" % param)
    ops = {o for r in pol["spec"]["matchConstraints"]["resourceRules"] for o in r.get("operations", [])}
    if not {"CREATE", "UPDATE"} <= ops:
        out.append("policy does not cover CREATE and UPDATE (got %s)" % sorted(ops))
    if pol["spec"].get("failurePolicy") != "Fail":
        out.append("policy failurePolicy is not Fail")
    name = pol["metadata"]["name"]
    bind = [d for d in docs if d.get("kind") == "ValidatingAdmissionPolicyBinding" and d["spec"].get("policyName") == name]
    if not bind:
        out.append("policy %s has no binding" % name)
    elif "Deny" not in bind[0]["spec"].get("validationActions", []):
        out.append("binding does not Deny")
    return out


def load(chart):
    docs = render(chart)
    cms = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "ConfigMap"}
    found = []
    for d in docs:
        if d.get("kind") != "RestDefinition":
            continue
        res = d["spec"]["resource"]
        if not res["kind"].endswith("Tags"):
            continue
        _, _, rest = d["spec"]["oasPath"].partition("configmap://")
        ns, name, key = rest.split("/")
        found.append((d, yaml.safe_load(cms[name]["data"][key])))
    load.docs = docs
    return found


def selftest(rd, doc):
    """One mutation per rule: each must be refused, and the pristine copy accepted."""
    if check(rd, doc):
        return ["the pristine definition was refused: %s" % check(rd, doc)]
    problems = []

    def mutate(label, fn):
        r, d = copy.deepcopy(rd), copy.deepcopy(doc)
        fn(r, d)
        if not check(r, d):
            problems.append("the check accepted a definition with %s" % label)

    def drop_unique(r, d):
        for s in d["components"]["schemas"].values():
            for p in (s.get("properties") or {}).values():
                p.pop("uniqueItems", None)

    def drop_min(r, d):
        for s in d["components"]["schemas"].values():
            for p in (s.get("properties") or {}).values():
                p.pop("minItems", None)

    def drop_nfb(r, d):
        for v in r["spec"]["resource"]["verbsDescription"]:
            v.pop("notFoundBody", None)

    def drop_mapping(r, d):
        for v in r["spec"]["resource"]["verbsDescription"]:
            if v["action"] == "delete":
                v.pop("requestFieldMapping", None)
                v.pop("fieldMapping", None)

    def drop_delete(r, d):
        r["spec"]["resource"]["verbsDescription"] = [
            v for v in r["spec"]["resource"]["verbsDescription"] if v["action"] != "delete"]

    mutate("uniqueItems removed", drop_unique)
    mutate("minItems removed", drop_min)
    mutate("notFoundBody removed", drop_nfb)
    mutate("the delete verb's path mapping removed", drop_mapping)
    mutate("the delete verb removed", drop_delete)

    docs = getattr(load, "docs", [])
    if docs and not check_policy(rd, docs):
        def pmut(label, fn):
            ds = copy.deepcopy(docs)
            fn(ds)
            if not check_policy(rd, ds):
                problems.append("the policy check accepted %s" % label)

        def vap(ds):
            # Only this tag kind's own policy: a mutation of another one proves nothing about check_policy.
            return [owner_policy(ds, rd["spec"]["resourceGroup"], rd["spec"]["resource"]["kind"].lower())]

        pmut("no policy", lambda ds: [ds.remove(d) for d in vap(ds)])
        pmut("no name rule", lambda ds: [d["spec"]["validations"].pop(0) for d in vap(ds)])
        pmut("no immutability rule", lambda ds: [d["spec"]["validations"].pop(1) for d in vap(ds)])
        def singular(ds):
            for d in vap(ds):
                for r in d["spec"]["matchConstraints"]["resourceRules"]:
                    r["resources"] = [x[:-1] for x in r["resources"]]

        def other_group(ds):
            for d in vap(ds):
                for r in d["spec"]["matchConstraints"]["resourceRules"]:
                    r["apiGroups"] = ["network.example.com"]

        def pinned_version(ds):
            for d in vap(ds):
                for r in d["spec"]["matchConstraints"]["resourceRules"]:
                    r["apiVersions"] = ["v1alpha1"]

        pmut("the singular resource name", singular)
        pmut("another API group", other_group)
        pmut("an apiVersions that is not *", pinned_version)
        pmut("no binding", lambda ds: [ds.remove(d) for d in ds[:] if d.get("kind") == "ValidatingAdmissionPolicyBinding"])
        pmut("a Warn-only binding", lambda ds: [d["spec"].update(validationActions=["Warn"]) for d in ds if d.get("kind") == "ValidatingAdmissionPolicyBinding"])
    return problems


def main(chart):
    found = load(chart)
    if not found:
        print("FAIL: no RestDefinition whose Kind ends in Tags was rendered -- nothing was checked")
        return 1
    st = selftest(*found[0])
    if st:
        for p in st:
            print("FAIL self-test: " + p)
        return 1
    bad = 0
    docs = load.docs
    policy_on = any(d.get("kind") == "ValidatingAdmissionPolicy" for d in docs)
    if not policy_on:
        print("note  no ValidatingAdmissionPolicy rendered (tagUniquenessPolicy.enabled=false): one-owner NOT enforced")
    for rd, doc in found:
        kind = rd["spec"]["resource"]["kind"]
        v = check(rd, doc)
        if policy_on:
            v += check_policy(rd, docs)
        if v:
            bad += 1
            for m in v:
                print("FAIL %s: %s" % (kind, m))
        else:
            print("ok    %s" % kind)
    print("checked %d tag kind(s); self-test passed (every mutation refused, pristine accepted)" % len(found))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "chart"))
