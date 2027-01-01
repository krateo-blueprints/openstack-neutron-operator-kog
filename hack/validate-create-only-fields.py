#!/usr/bin/env python3
"""Fail if an update could carry a field Neutron never changes, or an edit to such a field could go unnoticed.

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

THE UPDATE BODY ITSELF. Up to 0.6.4 the subnet, port and floating IP updates reused the create body, so every PUT
carried cidr, network_id and ip_version (or network_id, floating_network_id) and Neutron refused the whole of it:
400 "Cannot update read-only attribute", again and again, whatever the user had edited. READ_ONLY lists what
Neutron's API marks allow_put False; an update body that declares one of them is refused here, and so is an update
verb on an envelope the list does not know.

THE EDIT. Left out of the update, an edit to a create-only field would be accepted and lost. So each kind with
create-only fields must have a ValidatingAdmissionPolicy on UPDATE, with a binding that denies, that compares exactly
those fields (chart/templates/vap-create-only.yaml): one missing is an edit lost, one too many is an edit refused
although Neutron would take it.

It self-tests first: the check must refuse a RestDefinition built without compareScope and accept the same
one with it, so a detector that cannot fail cannot pass. Exit 1 on a violation, a failed self-test, or when no
RestDefinition was rendered at all (a gate with no input must not pass).
"""
import copy
import re
import subprocess
import sys

import yaml


# allow_put False in neutron-lib stable/2026.1 neutron_lib/api/definitions/{network,subnet,port,l3}.py and
# neutron stable/2026.1 neutron/extensions/securitygroup.py, plus what the project_id, timestamp and revision
# extensions add to each of them. By the envelope key of the body.
EVERY = {"id", "tenant_id", "project_id", "created_at", "updated_at", "revision_number"}
READ_ONLY = {
    "network": EVERY | {"status", "subnets"},
    "subnet": EVERY | {"network_id", "cidr", "ip_version", "subnetpool_id", "prefixlen", "ipv6_ra_mode",
                       "ipv6_address_mode", "shared"},
    "port": EVERY | {"status", "network_id"},
    "router": EVERY | {"status"},
    "floatingip": EVERY | {"status", "floating_network_id", "floating_ip_address", "subnet_id", "router_id"},
    "security_group": EVERY | {"security_group_rules"},
}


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


def read_only_sent(oas, rd):
    """The fields of the update body that Neutron refuses in a PUT. A tag set (PUT .../tags) has no envelope."""
    update = next((v for v in rd["spec"]["resource"].get("verbsDescription", []) if v["action"] == "update"), None)
    if update is None or update["path"].endswith("/tags"):
        return []
    bad = []
    for leaf in body_leaves(oas, update):
        envelope, _, rest = leaf.partition(".")
        if envelope not in READ_ONLY:
            bad.append("%s (envelope not in READ_ONLY: add it from Neutron's source)" % leaf)
        elif rest.split(".")[0] in READ_ONLY[envelope]:
            bad.append(leaf)
    return sorted(bad)


def policy_fault(oas, rd, docs):
    """None, or what is wrong with the policy that must refuse an edit to this kind's create-only fields."""
    only = create_only(oas, rd)
    res = rd["spec"]["resource"]
    lower = res["kind"].lower()
    target = (rd["spec"]["resourceGroup"], lower if lower.endswith("s") else lower + "s")
    guarded = set()
    for pol in (d for d in docs if d.get("kind") == "ValidatingAdmissionPolicy"):
        hit = any(target[0] in r["apiGroups"] and target[1] in r["resources"] and "UPDATE" in r["operations"]
                  for r in pol["spec"]["matchConstraints"]["resourceRules"])
        denies = any(b["spec"]["policyName"] == pol["metadata"]["name"] and "Deny" in b["spec"]["validationActions"]
                     for b in docs if b.get("kind") == "ValidatingAdmissionPolicyBinding")
        if not (hit and denies):
            continue
        envelope = next((m[1] for v in pol["spec"].get("variables", []) if v["name"] == "after"
                         for m in [re.fullmatch(r"dyn\(object\.spec\.(\w+)\)", v["expression"])] if m), None)
        if envelope is None:
            continue  # another policy on the same kind
        for v in pol["spec"]["validations"]:
            m = re.search(r"variables\.before\['([^']+)'\] == variables\.after\['([^']+)'\]", v["expression"])
            if m and m[1] == m[2]:
                guarded.add(envelope + "." + m[1])
    if guarded != only:
        return "create-only %s, but the policy guards %s" % (sorted(only), sorted(guarded))
    return None


def self_test_new(oas, rd, docs):
    """On a kind with create-only fields: the update sending the create body, and a policy that lost a field or its
    binding, must each be refused."""
    verbs = {v["action"]: v for v in rd["spec"]["resource"]["verbsDescription"]}
    envelope = sorted(create_only(oas, rd))[0].split(".")[0]
    bad = copy.deepcopy(oas)
    op = lambda o, v: o["paths"][v["path"]][v["method"].lower()]  # noqa: E731
    op(bad, verbs["update"])["requestBody"] = copy.deepcopy(op(bad, verbs["create"])["requestBody"])
    if envelope != "network" and not read_only_sent(bad, rd):  # the provider attributes are refused by ML2, not by the API
        raise SystemExit("FAIL self-test: an update body equal to the create body was accepted for %s" % envelope)
    if policy_fault(oas, rd, docs):
        return  # reported as a violation of the chart itself
    lost = copy.deepcopy(docs)
    for pol in lost:
        if pol.get("kind") == "ValidatingAdmissionPolicy":
            pol["spec"]["validations"] = pol["spec"]["validations"][1:]
    if not policy_fault(oas, rd, lost):
        raise SystemExit("FAIL self-test: a policy without one of the fields was accepted for %s" % envelope)
    if not policy_fault(oas, rd, [d for d in docs if d.get("kind") != "ValidatingAdmissionPolicyBinding"]):
        raise SystemExit("FAIL self-test: a policy without a binding was accepted for %s" % envelope)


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
            self_test_new(oas, rd, docs)
        sent = read_only_sent(oas, rd)
        if sent:
            failures += 1
            print("FAIL  %s: the update body declares %s, which Neutron refuses in every PUT" % (name, sent))
        fault = policy_fault(oas, rd, docs)
        if fault:
            failures += 1
            print("FAIL  %s: %s" % (name, fault))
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
