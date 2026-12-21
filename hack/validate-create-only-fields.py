#!/usr/bin/env python3
"""Fail if a RestDefinition has create-only fields but still compares them as drift.

WHY THIS EXISTS. A property that the create body declares and the update body does not is create-only
(NeutronNetwork's provider:network_type, provider:physical_network and provider:segmentation_id: Neutron's ML2
plugin refuses an update that changes them). rest-dynamic-controller compares the whole spec against the
observed object by default (compareScope "fullSpec"). A create-only field the user edited then reads as drift
forever: the update is issued, cannot carry the field, and the same difference is found again on the next
reconcile. `compareScope: updatable` narrows the comparison to the fields the update verb's body can express
(rest-dynamic-controller internal/tools/client/clienttools.go UpdatableBodyPaths), which is the declaration
that makes a create-only field safe.

WHAT IT CHECKS. For each rendered RestDefinition that has both a create and an update verb, it lists the leaf
paths of each request body (resolving local $refs, one level of the envelope key included). Leaves in create
but not update must be empty, or the RestDefinition must declare `compareScope: updatable`. A RestDefinition
that declares `compareScope: updatable` with nothing create-only is allowed (it is merely redundant).

It self-tests first: the check must refuse a RestDefinition built without compareScope and accept the same
one with it, so a detector that cannot fail cannot pass. Exit 1 on a violation, a failed self-test, or when no
RestDefinition was rendered at all (a gate with no input must not pass).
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


def resolve_ref(doc, node, depth=0):
    while isinstance(node, dict) and "$ref" in node:
        if depth > 32:
            raise ValueError("$ref chain too deep")
        ref = node["$ref"]
        if not ref.startswith("#/"):
            raise ValueError("only local $refs are supported: %s" % ref)
        cur = doc
        for seg in ref[2:].split("/"):
            cur = cur[seg]
        node = cur
        depth += 1
    return node


def leaves(doc, schema, prefix=""):
    """Dotted leaf paths. An array or an object with no declared properties is one leaf."""
    schema = resolve_ref(doc, schema)
    props = schema.get("properties") if isinstance(schema, dict) else None
    if schema.get("type") != "object" or not props:
        return {prefix} if prefix else set()
    out = set()
    for key, sub in props.items():
        out |= leaves(doc, sub, key if not prefix else prefix + "." + key)
    return out


def body_leaves(doc, verb):
    op = doc.get("paths", {}).get(verb["path"], {}).get(verb["method"].lower())
    if op is None:
        raise ValueError("%s %s is not in the OAS" % (verb["method"], verb["path"]))
    body = resolve_ref(doc, op.get("requestBody", {}))
    schema = body.get("content", {}).get("application/json", {}).get("schema")
    return leaves(doc, schema) if schema else set()


def create_only(oas, rd):
    verbs = {v["action"]: v for v in rd["spec"]["resource"].get("verbsDescription", [])}
    if "create" not in verbs or "update" not in verbs:
        return set()
    return body_leaves(oas, verbs["create"]) - body_leaves(oas, verbs["update"])


def violation(oas, rd):
    only = create_only(oas, rd)
    if only and rd["spec"]["resource"].get("compareScope") != "updatable":
        return sorted(only)
    return []


def self_test(oas, rd):
    """The detector must refuse the declaration it exists to refuse. Uses the first RestDefinition that has
    create-only fields; if none does, the self-test has nothing to mutate and says so."""
    if not create_only(oas, rd):
        return None
    good = copy.deepcopy(rd)
    good["spec"]["resource"]["compareScope"] = "updatable"
    bad = copy.deepcopy(rd)
    bad["spec"]["resource"].pop("compareScope", None)
    if violation(oas, good):
        raise SystemExit("FAIL self-test: a RestDefinition with compareScope updatable was refused")
    if not violation(oas, bad):
        raise SystemExit("FAIL self-test: a RestDefinition with create-only fields and no compareScope was accepted")
    return True


def main(chart):
    docs = render(chart)
    configmaps = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "ConfigMap"}
    rds = [d for d in docs if d.get("kind") == "RestDefinition"]
    if not rds:
        print("FAIL: no RestDefinition rendered from %s -- nothing was checked" % chart)
        return 1
    failures = 0
    tested = False
    with_create_only = 0
    for rd in rds:
        name = rd["metadata"]["name"]
        # oasPath is configmap://<namespace>/<name>/<key>
        _, _, rest = rd["spec"]["oasPath"].partition("://")
        _, cm, key = rest.split("/", 2)
        oas = yaml.safe_load(configmaps[cm]["data"][key])
        only = create_only(oas, rd)
        if only:
            with_create_only += 1
            if not tested:
                tested = bool(self_test(oas, rd))
        bad = violation(oas, rd)
        if bad:
            failures += 1
            print("FAIL  %s: create-only %s but compareScope is %r, so an edit reads as drift forever"
                  % (name, bad, rd["spec"]["resource"].get("compareScope")))
        else:
            print("ok    %s: %s" % (name, ("create-only %s, compareScope updatable" % sorted(only)) if only
                                    else "no create-only fields"))
    if not with_create_only:
        print("FAIL: no RestDefinition has create-only fields, so the self-test had nothing to mutate; "
              "if that is intended, delete this gate")
        return 1
    print("checked %d RestDefinitions, %d with create-only fields%s"
          % (len(rds), with_create_only, "; self-test passed" if tested else ""))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "chart"))
