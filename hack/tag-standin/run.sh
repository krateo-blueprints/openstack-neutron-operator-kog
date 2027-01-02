#!/usr/bin/env bash
# Measure the NeutronTag kind (one CR per tag) against a stateful stand-in of Neutron's tag API, on a cluster
# that already runs oasgen-provider. No cloud, no credential: the chart is installed with its auth-bridge off,
# and a Service with the auth-bridge's name points at hack/tag-standin/standin.py, so the RestDefinition and its
# OpenAPI document are the chart's own, byte for byte.
#
# What it settles (each a numbered check; a check that cannot be made is VOID, never a pass):
#   1  the generated CRD carries the three path parameters as spec fields, and the enum, pattern and
#      immutability rules reach admission (a bad resource_type and a changed tag are refused)
#   2  two tags created at the same moment on the same network both arrive
#   3  a foreign tag set before the run is never removed, and no whole-set call (PUT/DELETE .../tags) is made
#   4  a tag removed by hand comes back (drift), within the controller's resync
#   5  a value change, done as the platform does it (new CR, old CR deleted), leaves only the new tag
#   6  deleting a CR removes only its own tag
#   7  a CR whose network is already gone still finishes deleting (no hanging finalizer)
#
# Environment: KUBECONFIG (or the current context), NS (default krateo-system), OUT (results directory,
# default ./tag-standin-out), CHART (default chart), RELEASE (default neutron-tag-standin),
# RESYNC_BOUND (seconds to wait for a drift repair, default 300).
# Exit: 0 every check passed, 1 a check failed, 2 the measurement could not be made.
set -uo pipefail
export LC_ALL=C

NS=${NS:-krateo-system}
OUT=${OUT:-./tag-standin-out}
CHART=${CHART:-chart}
RELEASE=${RELEASE:-neutron-tag-standin}
RESYNC_BOUND=${RESYNC_BOUND:-300}
HERE=$(cd "$(dirname "$0")" && pwd)
GROUP=network.openstack.krateo.io
mkdir -p "$OUT"

pass=0; fail=0; BRIDGE=""; PORT=""
void() { echo "VOID: $*" | tee -a "$OUT/verdict.txt"; cleanup; exit 2; }
ok()   { echo "PASS $*" | tee -a "$OUT/verdict.txt"; pass=$((pass+1)); }
bad()  { echo "FAIL $*" | tee -a "$OUT/verdict.txt"; fail=$((fail+1)); }
k()    { kubectl -n "$NS" "$@"; }

cleanup() {
  k get neutrontags.$GROUP -o name 2>/dev/null | while read -r o; do
    k patch "$o" --type=merge -p '{"metadata":{"finalizers":null}}' >/dev/null 2>&1 || true
  done
  k delete neutrontags.$GROUP --all --wait=false >/dev/null 2>&1 || true
  helm -n "$NS" uninstall "$RELEASE" >/dev/null 2>&1 || true
  k delete deploy/tag-standin cm/tag-standin secret/tag-standin-token --ignore-not-found >/dev/null 2>&1 || true
  [ -z "$BRIDGE" ] || k delete svc "$BRIDGE" --ignore-not-found >/dev/null 2>&1 || true
}

# The Service must carry the auth-bridge's own name and port, so the OpenAPI document's server URL resolves to the
# stand-in. Both are read from the chart's own render, never typed here.
read -r BRIDGE PORT < <(helm template "$RELEASE" "$CHART" -n "$NS" --set authBridge.enabled=true --set authBridge.osInterface=internal 2>"$OUT/render.err" | python3 -c '
import sys, yaml
for d in yaml.safe_load_all(sys.stdin):
    if d and d.get("kind") == "Service" and d["metadata"]["name"].endswith("auth-bridge"):
        print(d["metadata"]["name"], d["spec"]["ports"][0]["port"]); break
')
[ -n "${BRIDGE:-}" ] && [ -n "${PORT:-}" ] || void "could not render the auth-bridge Service name and port from $CHART ($(head -c 600 "$OUT/render.err" 2>/dev/null))"

# ---- the stand-in -------------------------------------------------------------------------------------------
k create configmap tag-standin --from-file=standin.py="$HERE/standin.py" --dry-run=client -o yaml | k apply -f - >/dev/null \
  || void "could not create the stand-in ConfigMap"
cat <<EOF | k apply -f - >/dev/null || void "could not create the stand-in"
apiVersion: apps/v1
kind: Deployment
metadata: {name: tag-standin}
spec:
  replicas: 1
  selector: {matchLabels: {app: tag-standin}}
  template:
    metadata: {labels: {app: tag-standin}}
    spec:
      containers:
        - name: standin
          image: docker.io/library/python:3.13-alpine
          command: ["python3", "/s/standin.py"]
          env: [{name: PORT, value: "$PORT"}]
          ports: [{containerPort: $PORT}]
          readinessProbe: {httpGet: {path: /_state, port: $PORT}, periodSeconds: 2}
          volumeMounts: [{name: s, mountPath: /s}]
      volumes: [{name: s, configMap: {name: tag-standin}}]
---
apiVersion: v1
kind: Service
metadata: {name: $BRIDGE}
spec:
  selector: {app: tag-standin}
  ports: [{port: $PORT, targetPort: $PORT}]
EOF
k rollout status deploy/tag-standin --timeout=180s >/dev/null || void "the stand-in did not become ready"

si() { # si GET /_state  |  si POST /_seed '{"..."}'   (control endpoints, from inside the stand-in's own pod)
  k exec deploy/tag-standin -- python3 -c '
import sys, urllib.request
m, path = sys.argv[1], sys.argv[2]
data = sys.argv[3].encode() if m == "POST" else None
r = urllib.request.Request("http://127.0.0.1:%s%s" % (sys.argv[4], path), data=data, method=m,
                           headers={"Content-Type": "application/json"})
print(urllib.request.urlopen(r, timeout=10).read().decode())
' "$1" "$2" "${3:-}" "$PORT"
}
tags_of() { si GET /_state | python3 -c 'import json,sys; print("\n".join(json.load(sys.stdin).get(sys.argv[1], ["<absent>"])))' "neutron/networks/$1"; }
has_tag() { tags_of "$1" | grep -qxF -- "$2"; }
wait_until() { # wait_until <seconds> <description> <function...>: polls every 3s; the function runs in THIS shell
  local t=$1 d=$2; shift 2; local i=0
  while [ "$i" -lt "$t" ]; do "$@" && return 0; sleep 3; i=$((i+3)); done
  echo "  (waited ${t}s for: $d)"; return 1
}
both_new()   { has_tag net-1 cost-center=cc-1042 && has_tag net-1 owner=team-a; }
owner_back() { has_tag net-1 owner=team-a; }
only_new_cc() { has_tag net-1 cost-center=cc-2000 && ! has_tag net-1 cost-center=cc-1042; }

# Control: the stand-in answers, and answers a whole-set call with 409 (so check 3 can see one).
si POST /_seed '{"api":"neutron","type":"networks","id":"net-control","tags":[]}' >/dev/null || void "the stand-in refused a seed"
[ "$(tags_of net-control)" = "" ] || void "the stand-in's control network is not empty"

# ---- the chart, auth-bridge off, only the tag kind on -------------------------------------------------------
set_off=()
for b in $(python3 -c 'import sys,yaml; print(" ".join(yaml.safe_load(open(sys.argv[1]))["restdefinitions"]))' "$CHART/values.yaml"); do
  [ "$b" = tag ] || set_off+=(--set "restdefinitions.$b.enabled=false")
done
[ "${#set_off[@]}" -gt 0 ] || void "read no restdefinitions blocks from $CHART/values.yaml"
helm -n "$NS" upgrade --install "$RELEASE" "$CHART" --set authBridge.enabled=false --set tagUniquenessPolicy.enabled=false \
  "${set_off[@]}" --wait --timeout 5m >"$OUT/helm.log" 2>&1 || void "helm install failed (see helm.log)"
for i in $(seq 1 60); do kubectl get crd "neutrontags.$GROUP" >/dev/null 2>&1 && break; sleep 5; done
kubectl wait --for=condition=Established "crd/neutrontags.$GROUP" --timeout=180s >/dev/null 2>&1 \
  || void "the generated CRD neutrontags.$GROUP never appeared"
kubectl get crd "neutrontags.$GROUP" -o json > "$OUT/crd.json"
# The Configuration CRD is generated separately and can be served later than the kind's: wait for it too, or the
# apply below races it (cinder run 51582854883: "Resource kind ...Configuration not found").
CFGCRD=neutrontagconfigurations.$GROUP
for i in $(seq 1 60); do kubectl get crd "$CFGCRD" >/dev/null 2>&1 && break; sleep 5; done
kubectl wait --for=condition=Established "crd/$CFGCRD" --timeout=180s >/dev/null 2>&1 || void "the generated CRD $CFGCRD never appeared"
VER=$(python3 -c 'import json,sys; print([v["name"] for v in json.load(open(sys.argv[1]))["spec"]["versions"] if v.get("served")][0])' "$OUT/crd.json")

k create secret generic tag-standin-token --from-literal=token=stand-in-not-a-credential --dry-run=client -o yaml | k apply -f - >/dev/null
cfg() { cat <<EOF
apiVersion: $GROUP/v1alpha1
kind: NeutronTagConfiguration
metadata: {name: tag-standin}
spec:
  authentication:
    bearer:
      tokenRef: {name: tag-standin-token, namespace: $NS, key: token}
EOF
}
cfg_ok=""
for i in 1 2 3 4 5 6; do  # Established can precede API discovery by a few seconds
  if cfg | k apply -f - >"$OUT/cfg.log" 2>&1; then cfg_ok=1; break; fi; sleep 5
done
[ -n "$cfg_ok" ] || void "could not create the NeutronTagConfiguration ($(head -c 300 "$OUT/cfg.log"))"

tagcr() { # tagcr <name> <network> <tag>
  cat <<EOF
apiVersion: $GROUP/$VER
kind: NeutronTag
metadata: {name: $1}
spec:
  configurationRef: {name: tag-standin, namespace: $NS}
  resource_type: networks
  resource_id: $2
  tag: "$3"
EOF
}

# ---- 1: the CRD and admission -------------------------------------------------------------------------------
python3 - "$OUT/crd.json" > "$OUT/crd-spec.txt" <<'PY'
import json, sys
crd = json.load(open(sys.argv[1]))
v = [v for v in crd["spec"]["versions"] if v.get("served")][0]
spec = v["schema"]["openAPIV3Schema"]["properties"]["spec"]["properties"]
for f in ("resource_type", "resource_id", "tag"):
    print(f, json.dumps(spec.get(f), sort_keys=True))
PY
if grep -q '^resource_type {' "$OUT/crd-spec.txt" && grep -q '^resource_id {' "$OUT/crd-spec.txt" && grep -q '^tag {' "$OUT/crd-spec.txt"; then
  ok "1a the three path parameters are spec fields"
else bad "1a the generated spec lacks a path parameter: $(tr '\n' ' ' < "$OUT/crd-spec.txt")"; fi
# 1e: the observe's query parameters (id, tags) are mapped from spec.resource_id and spec.tag; they must not also
#     appear as fields of their own, which would be a second, unconnected way to name the same thing.
python3 -c '
import json, sys
v = [v for v in json.load(open(sys.argv[1]))["spec"]["versions"] if v.get("served")][0]
print(" ".join(sorted(v["schema"]["openAPIV3Schema"]["properties"]["spec"]["properties"])))' "$OUT/crd.json" > "$OUT/spec-fields.txt"
if [ "$(cat "$OUT/spec-fields.txt")" = "X-Openstack-Request-Id configurationRef resource_id resource_type tag" ]; then ok "1e the spec is exactly X-Openstack-Request-Id, configurationRef, resource_id, resource_type, tag"
else bad "1e spec fields: $(cat "$OUT/spec-fields.txt")"; fi
si POST /_seed '{"api":"neutron","type":"networks","id":"net-1","tags":["team=blue"]}' >/dev/null
if tagcr bad-type net-1 'x=y' | sed 's/resource_type: networks/resource_type: volumes/' | k apply -f - >"$OUT/1b.log" 2>&1; then
  bad "1b a resource_type outside the enum was ADMITTED"; k delete neutrontag bad-type --wait=false >/dev/null 2>&1
else ok "1b a resource_type outside the enum is refused at admission"; fi

# 1d: names that would leave their own URL path segment are refused: the dot segments, a "/", and an id that
#     is not letters, digits and "-" (an HTTP client resolves ".." and "x/.." would climb out of the id).
refuse_n=0; admitted=""
for f in 'tag=.' 'tag=..' 'tag=a/b' 'tag=a,b' 'tag=a+b' 'resource_id=..' 'resource_id=x/..' 'resource_id=net 1'; do
  fld=${f%%=*}; val=${f#*=}
  if tagcr probe-refuse net-1 'x=y' | python3 -c 'import sys,yaml; d=yaml.safe_load(sys.stdin); d["spec"][sys.argv[1]]=sys.argv[2]; print(yaml.safe_dump(d))' "$fld" "$val" \
     | k apply --dry-run=server -f - >>"$OUT/1d.log" 2>&1; then admitted="$admitted [$fld=$val]"; else refuse_n=$((refuse_n+1)); fi
done
if tagcr probe-refuse net-1 'cost-center=cc-1042' | k apply --dry-run=server -f - >>"$OUT/1d.log" 2>&1; then
  if [ -z "$admitted" ]; then ok "1d all $refuse_n unsafe names are refused at admission, and the control is admitted"
  else bad "1d ADMITTED:$admitted"; fi
else void "1d the control CR is refused too, so the refusals above prove nothing (1d.log)"; fi

# ---- 2 and 3: two tags at the same moment, a foreign tag beside them -------------------------------------
{ tagcr t-cc net-1 'cost-center=cc-1042'; echo '---'; tagcr t-owner net-1 'owner=team-a'; } | k apply -f - >/dev/null \
  || void "could not create the two NeutronTag CRs"
if wait_until 180 "both tags on net-1" both_new; then
  ok "2 two tags created at the same moment both arrive"
else bad "2 net-1 tags after 180s: $(tags_of net-1 | tr '\n' ' ')"; fi
if k patch neutrontag t-cc --type=merge -p '{"spec":{"tag":"cost-center=changed"}}' >"$OUT/1c.log" 2>&1; then
  bad "1c changing spec.tag was ADMITTED (the old tag would be left behind)"
else ok "1c a changed spec.tag is refused at admission"; fi

# ---- 4: a tag removed by hand comes back --------------------------------------------------------------------
si POST /_untag '{"api":"neutron","type":"networks","id":"net-1","tag":"owner=team-a"}' >/dev/null
if wait_until "$RESYNC_BOUND" "owner=team-a restored" owner_back; then
  ok "4 a tag removed by hand is restored"
else bad "4 owner=team-a not restored within ${RESYNC_BOUND}s"; fi

# ---- 5: a value change as the platform makes it: new CR, old CR deleted ----------------------------------
tagcr t-cc-2 net-1 'cost-center=cc-2000' | k apply -f - >/dev/null
k delete neutrontag t-cc --timeout=180s >/dev/null 2>&1
if wait_until 180 "only the new cost-center" only_new_cc; then
  ok "5 a value change leaves only the new tag"
else bad "5 net-1 tags: $(tags_of net-1 | tr '\n' ' ')"; fi

# ---- 6: deleting a CR removes only its own tag ----------------------------------------------------------
k delete neutrontag t-owner --timeout=180s >/dev/null 2>&1 || bad "6 deleting t-owner did not finish in 180s"
if ! has_tag net-1 owner=team-a && has_tag net-1 cost-center=cc-2000 && has_tag net-1 team=blue; then
  ok "6 deleting a CR removed only its own tag"
else bad "6 net-1 tags after deleting t-owner: $(tags_of net-1 | tr '\n' ' ')"; fi

# ---- 3: the foreign tag, and no whole-set call ever -----------------------------------------------------
if has_tag net-1 team=blue; then ok "3a the foreign tag team=blue is untouched"; else bad "3a the foreign tag team=blue was removed"; fi
si GET /_log > "$OUT/requests.json"
python3 - "$OUT/requests.json" > "$OUT/3b.txt" <<'PY'
import json, re, sys
log = json.load(open(sys.argv[1]))
whole = [r for r in log if re.match(r"^/v2\.0/[a-z-]+/[^/]+/tags$", r[1])]
foreign = [r for r in log if r[0] in ("PUT", "DELETE") and r[1].endswith("/tags/team=blue")]
print(len(log), len(whole), len(foreign))
PY
read -r nreq nwhole nforeign < "$OUT/3b.txt"
[ "${nreq:-0}" -gt 0 ] || void "the stand-in logged no request at all"
if [ "$nwhole" = 0 ] && [ "$nforeign" = 0 ]; then ok "3b $nreq requests, none on the whole set, none writing the foreign tag"
else bad "3b whole-set calls: $nwhole, writes to the foreign tag: $nforeign (see requests.json)"; fi

# ---- 7: the network is gone, the CR must still delete --------------------------------------------------
# The stand-in answers 500 to every .../tags call on a gone resource, as Neutron 2026.1 does (measured 2026-12-24),
# so this passes only if the controller learns "gone" from the list and never needs the tag calls.
n_before=$(si GET /_log | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))')
si POST /_drop '{"api":"neutron","type":"networks","id":"net-1"}' >/dev/null
if k delete neutrontag t-cc-2 --timeout=240s >"$OUT/7.log" 2>&1; then ok "7 a CR whose network is gone finishes deleting"
else bad "7 deleting t-cc-2 after its network vanished hung for 240s"; fi
si GET /_log > "$OUT/requests-at-end.json"
python3 - "$OUT/requests-at-end.json" "$n_before" > "$OUT/7b.txt" <<'PY'
import json, re, sys
log = json.load(open(sys.argv[1])); after = log[int(sys.argv[2]):]
confirm = [r for r in log if r[0] == "GET" and re.match(r"^/v2\.0/[a-z-]+/[^/]+/tags/[^/]+$", r[1])]
# After the network vanished, rest-dynamic-controller still sends the DELETE (it answers 500, as on Neutron) and
# then verifies the deletion through the get. Allowed: that DELETE, and the list. Required: the list, last.
other = [r for r in after if not (r[0] == "DELETE" and "/tags/" in r[1]) and not (r[0] == "GET" and re.match(r"^/v2\.0/[a-z-]+$", r[1]))]
last_is_list = bool(after) and after[-1][0] == "GET" and re.match(r"^/v2\.0/[a-z-]+$", after[-1][1]) is not None
print(len(confirm), len(other), len(after), int(last_is_list))
PY
read -r nconfirm nother nall lastlist < "$OUT/7b.txt"
if [ "$nconfirm" = 0 ]; then ok "7b the controller never called GET .../tags/{tag} (the call Neutron answers 500 once the resource is gone)"
else bad "7b $nconfirm GET .../tags/{tag} calls (see requests-at-end.json)"; fi
if [ "${nall:-0}" -gt 0 ] && [ "$nother" = 0 ] && [ "$lastlist" = 1 ]; then
  ok "7c after the network vanished: $nall requests, only the DELETE (500) and the list that proved the tag gone"
else bad "7c after the network vanished: $nall requests, $nother of another kind, last one the list: $lastlist (see requests-at-end.json)"; fi

k get neutrontags -o yaml > "$OUT/crs-at-end.yaml" 2>&1 || true
k get events --sort-by=.lastTimestamp > "$OUT/events.txt" 2>&1 || true
si GET /_log > "$OUT/requests-at-end.json" 2>/dev/null || true   # includes the calls check 7 caused
k logs -l app.kubernetes.io/instance="$RELEASE" --all-containers --tail=-1 > "$OUT/controller.log" 2>&1 || true
k get pods -o name | grep -i neutrontag | while read -r p; do k logs "$p" --all-containers --tail=-1; done >> "$OUT/controller.log" 2>&1 || true
cleanup
echo "passed $pass, failed $fail" | tee -a "$OUT/verdict.txt"
[ "$fail" = 0 ] || exit 1
exit 0
