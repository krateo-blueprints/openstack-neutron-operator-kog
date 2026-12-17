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
        ["helm", "template", "release", chart, "--namespace", "krateo-system"],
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
    for rd, doc in found:
        kind = rd["spec"]["resource"]["kind"]
        v = check(rd, doc)
        if v:
            bad += 1
            for m in v:
                print("FAIL %s: %s" % (kind, m))
        else:
            print("ok    %s" % kind)
    print("checked %d tag kind(s); self-test passed (5 mutations refused, pristine accepted)" % len(found))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "chart"))
