#!/usr/bin/env python3
"""Refuse a kind added after 0.4.1 whose OpenAPI ConfigMap does not survive going back to an older chart.

WHY THIS EXISTS. rest-dynamic-controller reads the kind's OpenAPI document from the ConfigMap named in
spec.oasPath for every call, the DELETE included. Going back to a chart that does not have the kind makes Helm
remove the kind's RestDefinition and its ConfigMap. oasgen-provider holds the RestDefinition, the CRD, the
controller and its rights until the last object is gone; nothing holds the ConfigMap. Without it every object of
the kind stays in deletion for good ("configmaps ... not found"). Nothing in a render, an install or an upgrade
shows that; only going back does.

WHAT IT CHECKS. The chart is rendered with EVERY kind of values.yaml switched on. Each RestDefinition must name a
ConfigMap of the same render, and that ConfigMap must carry `helm.sh/resource-policy: keep` (exactly: Helm
compares the value case-sensitively), unless the kind's key is in BASELINE. BASELINE is the kinds that 0.4.1
already had: going back to it does not remove them. It is closed: a new kind is NOT added to it, its ConfigMap
gets the annotation. A BASELINE entry the chart no longer has is refused too.

It then plants the faults it is for and fails if one is accepted: each kept ConfigMap without the annotation and
with the value `Keep`, a new kind without it, and a render without any RestDefinition.

Usage: hack/validate-kept-configmaps.py [chart-dir]   (the chart with CHART_VERSION stamped; needs helm, PyYAML)
Exit 1 on any violation, or when there is nothing to check.
"""
import copy
import re
import subprocess
import sys

import yaml

BASELINE = {
    "floatingip",
    "network",
    "network_tags",
    "port",
    "router",
    "router_interface",
    "router_tags",
    "security_group",
    "security_group_rule",
    "subnet",
    "subnet_tags",
}
POLICY = "helm.sh/resource-policy"
RELEASE, NAMESPACE = "release", "krateo-system"


def render(chart):
    """The chart's documents with every kind on, and the kinds of values.yaml."""
    with open(chart + "/values.yaml") as f:
        kinds = sorted(yaml.safe_load(f)["restdefinitions"])
    cmd = ["helm", "template", RELEASE, chart, "--namespace", NAMESPACE,
           "--set", "authBridge.osInterface=public"]
    for k in kinds:
        cmd += ["--set", "restdefinitions.%s.enabled=true" % k]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr)
        raise SystemExit("FAIL: helm template %s failed -- nothing was checked" % chart)
    return [d for d in yaml.safe_load_all(proc.stdout) if d], kinds


def key_of(rd):
    """The values.yaml key of a RestDefinition: its name without the release, in underscores."""
    name = rd["metadata"]["name"]
    return name[len(RELEASE) + 1:].replace("-", "_") if name.startswith(RELEASE + "-") else name


def check(docs, kinds):
    """(violations, keys whose ConfigMap is kept)."""
    rds = {key_of(d): d for d in docs if d.get("kind") == "RestDefinition"}
    cms = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "ConfigMap"}
    if not rds:
        return ["the render holds no RestDefinition -- nothing was checked"], []
    out, kept = [], []
    if sorted(rds) != sorted(kinds):
        out.append("RestDefinitions %s are not the kinds of values.yaml %s: a kind that does not render is not checked"
                   % (sorted(rds), sorted(kinds)))
    for gone in sorted(BASELINE - set(rds)):
        out.append("BASELINE names %s, which the chart does not have" % gone)
    for key, rd in sorted(rds.items()):
        m = re.fullmatch(r"configmap://([^/]+)/([^/]+)/(.+)", rd["spec"]["oasPath"])
        cm = cms.get(m.group(2)) if m and m.group(1) == NAMESPACE else None
        if cm is None or m.group(3) not in (cm.get("data") or {}):
            out.append("%s: oasPath %s is no ConfigMap of this render" % (key, rd["spec"]["oasPath"]))
            continue
        if key in BASELINE:
            continue
        value = (cm["metadata"].get("annotations") or {}).get(POLICY)
        if value == "keep":
            kept.append(key)
        else:
            out.append("%s: ConfigMap %s has %s: %r, want 'keep' (going back to a chart without this kind would "
                       "leave its objects in deletion for good)" % (key, m.group(2), POLICY, value))
    return out, kept


def planted(docs, kinds, kept):
    """The faults this gate is for; returns those it accepted."""
    def config_map(copy_, key):
        rd = next(d for d in copy_ if d.get("kind") == "RestDefinition" and key_of(d) == key)
        name = rd["spec"]["oasPath"].split("/")[3]
        return rd, next(d for d in copy_ if d.get("kind") == "ConfigMap" and d["metadata"]["name"] == name)

    accepted, seen = [], 0

    def must_refuse(label, copy_, kinds_, want):
        nonlocal seen
        found = check(copy_, kinds_)[0]
        seen += 1
        if not any(want in f for f in found):
            accepted.append("%s (got %s)" % (label, found))

    for key in kept:
        for label, value in (("no annotation", None), ("the value Keep", "Keep")):
            c = copy.deepcopy(docs)
            _, cm = config_map(c, key)
            cm["metadata"]["annotations"] = {} if value is None else {POLICY: value}
            must_refuse("%s with %s" % (key, label), c, kinds, "%s: ConfigMap" % key)
    # A new kind, copied from a BASELINE one as an author would: its ConfigMap has no annotation.
    c = copy.deepcopy(docs)
    rd, cm = (copy.deepcopy(x) for x in config_map(c, sorted(BASELINE)[0]))
    cm["metadata"]["name"] = rd["metadata"]["name"] = RELEASE + "-planted-kind"
    parts = rd["spec"]["oasPath"].split("/")
    parts[3] = cm["metadata"]["name"]
    rd["spec"]["oasPath"] = "/".join(parts)
    must_refuse("a new kind without the annotation", c + [rd, cm], kinds + ["planted_kind"], "planted_kind: ConfigMap")
    must_refuse("a render without RestDefinitions", [d for d in docs if d.get("kind") != "RestDefinition"], kinds,
                "no RestDefinition")
    return accepted, seen


def main(chart):
    docs, kinds = render(chart)
    out, kept = check(docs, kinds)
    if not out and not kept:
        out.append("no ConfigMap is kept, and the chart has kinds added after 0.4.1")
    if not out:
        accepted, seen = planted(docs, kinds, kept)
        out += ["planted fault accepted: %s" % a for a in accepted]
        print("%d kinds, kept: %s; planted faults refused: %d of %d" % (len(kinds), ", ".join(kept), seen - len(accepted), seen))
    for o in out:
        print("::error::" + o)
    return 1 if out else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "chart"))
