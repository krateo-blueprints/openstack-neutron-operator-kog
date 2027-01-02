#!/usr/bin/env bash
# PROOF ON A REAL OPENSTACK: NeutronTag (this repo) and VolumeMetadataItem (openstack-cinder-provider-kog) set,
# change and remove ONE tag or key each, and leave every other tag or key alone.
#
# Written for a disposable krateo-openstack-blueprint install with kogCredentials.enabled, run by its owner after
# their own checks. It creates its own project, network and volume, and removes them again, also after a failure.
#
# Environment:
#   KUBECONFIG      the cluster (or the current context)
#   NS              the OpenStack namespace (default openstack); the Secret openstack-kog-clouds must be there
#   OUT             results directory (default ./tag-proof-out)
#   CHART_NEUTRON   this repo's chart directory, stamped (version not CHART_VERSION)
#   CHART_CINDER    openstack-cinder-provider-kog's chart directory, stamped
#   OS_INTERFACE    the catalog interface the auth-bridges use (default internal: they run inside the install)
#   RESYNC_BOUND    seconds to wait for a drift repair (default 420)
# Exit: 0 every check passed, 1 a check failed, 2 could not test.
#
# NO SECRET IS READ BY THIS SCRIPT. The Secret openstack-kog-clouds is only checked for existence and mounted
# into two pods: the charts' own auth-bridges, and one openstack-client pod used to create the test resources and
# to read their tags back. Inside that pod a second clouds.yaml, scoped to the test project, is derived from the
# mounted one by a few lines of Python and never printed. Every openstack command asks for named columns only.
set -uo pipefail
export LC_ALL=C

NS=${NS:-openstack}
OUT=${OUT:-./tag-proof-out}
OS_INTERFACE=${OS_INTERFACE:-internal}
RESYNC_BOUND=${RESYNC_BOUND:-420}
SECRET=openstack-kog-clouds
RUN=tp$(date +%s | tail -c 7)        # short and unique: tp123456
PROJECT=kog-tag-proof-$RUN
NET=kog-tag-proof-$RUN
VOL=kog-tag-proof-$RUN
RN=tag-proof-neutron
RC=tag-proof-cinder
NGROUP=network.openstack.krateo.io
CGROUP=blockstorage.openstack.krateo.io
CLI=tag-proof-cli
mkdir -p "$OUT"
: > "$OUT/verdict.txt"

pass=0; fail=0; NET_ID=""; VOL_ID=""; PROJECT_ID=""
ok()  { echo "PASS $*" | tee -a "$OUT/verdict.txt"; pass=$((pass+1)); }
bad() { echo "FAIL $*" | tee -a "$OUT/verdict.txt"; fail=$((fail+1)); }
k()   { kubectl -n "$NS" "$@"; }
os()  { k exec "$CLI" -- env OS_CLOUD=openstack openstack "$@"; }      # admin, as the auth-bridges are
osp() { k exec "$CLI" -- env OS_CLOUD=proof openstack "$@"; }          # scoped to the test project

cleanup() {
  echo "cleanup" >> "$OUT/verdict.txt"
  for plural in neutrontags.$NGROUP volumemetadataitems.$CGROUP; do
    k delete "$plural" -l tag-proof="$RUN" --timeout=120s >/dev/null 2>&1 || true
    k get "$plural" -l tag-proof="$RUN" -o name 2>/dev/null | while read -r o; do
      k patch "$o" --type=merge -p '{"metadata":{"finalizers":null}}' >/dev/null 2>&1 || true
    done
  done
  helm -n "$NS" uninstall "$RN" >/dev/null 2>&1 || true
  helm -n "$NS" uninstall "$RC" >/dev/null 2>&1 || true
  k delete secret tag-proof-token --ignore-not-found >/dev/null 2>&1 || true
  if k get pod "$CLI" >/dev/null 2>&1; then
    [ -z "$VOL_ID" ] || osp volume delete "$VOL_ID" >/dev/null 2>&1 || true
    [ -z "$NET_ID" ] || os network delete "$NET_ID" >/dev/null 2>&1 || true
    if [ -n "$VOL_ID" ]; then  # a volume deletes asynchronously; the project goes only once it is gone
      for i in $(seq 1 40); do osp volume show "$VOL_ID" -f value -c id >/dev/null 2>&1 || break; sleep 3; done
    fi
    [ -z "$PROJECT_ID" ] || os project delete "$PROJECT_ID" >/dev/null 2>&1 || true
  fi
  k delete pod "$CLI" --ignore-not-found --wait=false >/dev/null 2>&1 || true
}
void() { echo "VOID: $*" | tee -a "$OUT/verdict.txt"; cleanup; exit 2; }
trap 'cleanup; exit 2' INT TERM

# ---- preconditions: each missing one is "could not test" ---------------------------------------------------
kubectl version >/dev/null 2>&1 || void "the cluster does not answer (KUBECONFIG)"
k get secret "$SECRET" -o name >/dev/null 2>&1 || void "Secret $SECRET is not in namespace $NS (kogCredentials.enabled)"
kubectl get crd restdefinitions.ogen.krateo.io >/dev/null 2>&1 || void "oasgen-provider is not installed (no RestDefinition CRD)"
for c in "${CHART_NEUTRON:-}" "${CHART_CINDER:-}"; do
  [ -n "$c" ] && [ -f "$c/Chart.yaml" ] || void "CHART_NEUTRON and CHART_CINDER must be chart directories"
  grep -q 'CHART_VERSION' "$c/Chart.yaml" && void "$c/Chart.yaml is not stamped (version: CHART_VERSION)"
done
kubectl get deploy -A -o jsonpath='{range .items[*]}{.spec.template.spec.containers[*].image}{"\n"}{end}' 2>/dev/null \
  | grep -E 'oasgen-provider|rest-dynamic-controller' | sort | uniq -c > "$OUT/oasgen-images.txt" || true
echo "run $RUN, oasgen images:" >> "$OUT/verdict.txt"; cat "$OUT/oasgen-images.txt" >> "$OUT/verdict.txt"

# ---- the client pod and the test project ------------------------------------------------------------------
# The same openstack-client image the auth-bridges run, read from the chart (awk: no YAML library is assumed here).
IMAGE=$(awk '/^authBridge:/{a=1;next} a&&/^[^ #]/{exit} a&&/^  image:/{i=1;next} i&&/^    repository:/{r=$2} i&&/^    tag:/{gsub(/"/,"",$2);t=$2} END{if(r&&t)print r":"t}' "$CHART_NEUTRON/values.yaml")
[ -n "$IMAGE" ] || void "could not read authBridge.image from $CHART_NEUTRON/values.yaml"
cat <<EOF | k apply -f - >/dev/null || void "could not create the client pod"
apiVersion: v1
kind: Pod
metadata: {name: $CLI, labels: {tag-proof: "$RUN"}}
spec:
  restartPolicy: Never
  containers:
    - name: cli
      image: $IMAGE
      command: ["sleep", "7200"]
      volumeMounts:
        - {name: clouds, mountPath: /etc/openstack-admin, readOnly: true}
        - {name: work, mountPath: /etc/openstack}
  volumes:
    - name: clouds
      secret: {secretName: $SECRET}
    - name: work
      emptyDir: {}
EOF
k wait --for=condition=Ready "pod/$CLI" --timeout=300s >/dev/null 2>&1 || void "the client pod did not become ready"
k exec "$CLI" -- cp /etc/openstack-admin/clouds.yaml /etc/openstack/clouds.yaml || void "the Secret has no clouds.yaml key"
os token issue -f value -c expires >/dev/null 2>&1 || void "the admin cloud 'openstack' cannot get a token"

PROJECT_ID=$(os project create "$PROJECT" --description "kog tag proof $RUN, deleted at the end" -f value -c id 2>"$OUT/err.txt") \
  || void "could not create project $PROJECT ($(head -c 300 "$OUT/err.txt"))"
USER_ID=$(os token issue -f value -c user_id) || void "could not read the admin user id"
os role add --project "$PROJECT_ID" --user "$USER_ID" admin >/dev/null 2>"$OUT/err.txt" \
  || void "could not give the admin user a role on $PROJECT ($(head -c 300 "$OUT/err.txt"))"
# The project-scoped cloud: the same auth, scoped to the test project. Built and kept inside the pod.
k exec "$CLI" -- python3 -c '
import sys, yaml
p = "/etc/openstack/clouds.yaml"
d = yaml.safe_load(open(p))
c = dict(d["clouds"]["openstack"]); a = dict(c["auth"])
for x in ("project_name", "project_domain_name", "project_domain_id", "tenant_name", "tenant_id", "system_scope", "domain_id", "domain_name"):
    a.pop(x, None)
a["project_id"] = sys.argv[1]; c["auth"] = a; d["clouds"]["proof"] = c
yaml.safe_dump(d, open(p, "w"))
' "$PROJECT_ID" || void "could not derive the project-scoped cloud"
for i in $(seq 1 10); do osp token issue -f value -c project_id >/dev/null 2>&1 && break; sleep 3; done
[ "$(osp token issue -f value -c project_id 2>/dev/null)" = "$PROJECT_ID" ] || void "the project-scoped cloud does not scope to $PROJECT"

NET_ID=$(os network create "$NET" --project "$PROJECT_ID" -f value -c id 2>"$OUT/err.txt") || void "could not create the network ($(head -c 300 "$OUT/err.txt"))"
VOL_ID=$(osp volume create "$VOL" --size 1 -f value -c id 2>"$OUT/err.txt") || void "could not create the volume ($(head -c 300 "$OUT/err.txt"))"
for i in $(seq 1 60); do [ "$(osp volume show "$VOL_ID" -f value -c status 2>/dev/null)" = available ] && break; sleep 5; done
[ "$(osp volume show "$VOL_ID" -f value -c status 2>/dev/null)" = available ] || void "the volume never became available"

# The foreign tag and key, set as somebody else would.
os network set --tag team=blue "$NET_ID" || void "could not set the foreign tag"
osp volume set --property team=blue "$VOL_ID" || void "could not set the foreign key"

tags_of()  { os network show "$NET_ID" -f json -c tags 2>/dev/null | python3 -c 'import json,sys; print("\n".join(sorted(json.load(sys.stdin)["tags"])))'; }
meta_of()  { osp volume show "$VOL_ID" -f json -c properties 2>/dev/null | python3 -c 'import json,sys; p=json.load(sys.stdin)["properties"] or {}; print("\n".join("%s=%s" % kv for kv in sorted(p.items())))'; }
has_tag()  { tags_of | grep -qxF -- "$1"; }
has_kv()   { meta_of | grep -qxF -- "$1"; }
has_key()  { meta_of | grep -q -- "^$1="; }
wait_until() { local t=$1 d=$2; shift 2; local i=0
  while [ "$i" -lt "$t" ]; do "$@" && return 0; sleep 5; i=$((i+5)); done; echo "  (waited ${t}s for: $d)"; return 1; }
[ "$(tags_of)" = "team=blue" ] || void "the network's tags read back as '$(tags_of | tr '\n' ' ')', not 'team=blue'"
[ "$(meta_of)" = "team=blue" ] || void "the volume's metadata reads back as '$(meta_of | tr '\n' ' ')', not 'team=blue'"

# ---- the two charts, only the per-tag kinds on ------------------------------------------------------------
# --set restdefinitions.<b>.enabled=false for every block but the one under test (top-level keys of `restdefinitions:`).
offs() { awk -v keep="$2" '/^restdefinitions:/{r=1;next} r&&/^[^ #]/{exit} r&&/^  [a-z_]+:[ ]*$/{b=$1; sub(":","",b); if (b!=keep) printf "--set restdefinitions.%s.enabled=false ", b}' "$1"; }
[ -n "$(offs "$CHART_NEUTRON/values.yaml" tag)" ] && [ -n "$(offs "$CHART_CINDER/values.yaml" volume_metadata_item)" ] \
  || void "could not read the restdefinitions blocks of the two charts"
# The caller's token of both bridges: random, made for this run and removed with it. A chart without the value takes no flag.
k create secret generic tag-proof-token --from-literal=token="$(openssl rand -hex 32)" --dry-run=client -o yaml | k apply -f - >/dev/null
caller() { grep -q '^  callerToken:' "$1/values.yaml" && echo "--set authBridge.callerToken.secretName=tag-proof-token --set authBridge.callerToken.create=false"; }
# shellcheck disable=SC2046
helm -n "$NS" upgrade --install "$RN" "$CHART_NEUTRON" $(offs "$CHART_NEUTRON/values.yaml" tag) $(caller "$CHART_NEUTRON") \
  --set tagUniquenessPolicy.enabled=false --set authBridge.cloudsSecret="$SECRET" --set authBridge.osCloud=openstack \
  --set authBridge.osInterface="$OS_INTERFACE" --wait --timeout 10m >"$OUT/helm-neutron.log" 2>&1 || void "neutron chart install failed ($(tail -c 400 "$OUT/helm-neutron.log"))"
# shellcheck disable=SC2046
helm -n "$NS" upgrade --install "$RC" "$CHART_CINDER" $(offs "$CHART_CINDER/values.yaml" volume_metadata_item) $(caller "$CHART_CINDER") \
  --set authBridge.cloudsSecret="$SECRET" --set authBridge.osCloud=openstack \
  --set authBridge.osInterface="$OS_INTERFACE" --wait --timeout 10m >"$OUT/helm-cinder.log" 2>&1 || void "cinder chart install failed ($(tail -c 400 "$OUT/helm-cinder.log"))"
# The Configuration CRDs are generated separately and can be served later than the kinds' (stand-in run
# 51582854883 raced exactly that), so all four are waited for.
for crd in neutrontags.$NGROUP volumemetadataitems.$CGROUP neutrontagconfigurations.$NGROUP volumemetadataitemconfigurations.$CGROUP; do
  for i in $(seq 1 60); do kubectl get crd "$crd" >/dev/null 2>&1 && break; sleep 5; done
  kubectl wait --for=condition=Established "crd/$crd" --timeout=180s >/dev/null 2>&1 || void "the generated CRD $crd never appeared"
done
served() { kubectl get crd "$1" -o json | python3 -c 'import json,sys; print([v["name"] for v in json.load(sys.stdin)["spec"]["versions"] if v.get("served")][0])'; }
NVER=$(served neutrontags.$NGROUP); CVER=$(served volumemetadataitems.$CGROUP)
cfgs() { cat <<EOF
apiVersion: $NGROUP/v1alpha1
kind: NeutronTagConfiguration
metadata: {name: tag-proof}
spec: {authentication: {bearer: {tokenRef: {name: tag-proof-token, namespace: $NS, key: token}}}}
---
apiVersion: $CGROUP/v1alpha1
kind: VolumeMetadataItemConfiguration
metadata: {name: tag-proof}
spec: {authentication: {bearer: {tokenRef: {name: tag-proof-token, namespace: $NS, key: token}}}}
EOF
}
cfg_ok=""
for i in 1 2 3 4 5 6; do  # Established can precede API discovery by a few seconds
  if cfgs | k apply -f - >"$OUT/cfg.log" 2>&1; then cfg_ok=1; break; fi; sleep 5
done
[ -n "$cfg_ok" ] || void "could not create the two Configurations ($(head -c 300 "$OUT/cfg.log"))"
tagcr()  { printf 'apiVersion: %s/%s\nkind: NeutronTag\nmetadata: {name: %s, labels: {tag-proof: "%s"}}\nspec:\n  configurationRef: {name: tag-proof, namespace: %s}\n  resource_type: networks\n  resource_id: %s\n  tag: "%s"\n' \
  "$NGROUP" "$NVER" "$1" "$RUN" "$NS" "$NET_ID" "$2"; }
itemcr() { printf 'apiVersion: %s/%s\nkind: VolumeMetadataItem\nmetadata: {name: %s, labels: {tag-proof: "%s"}}\nspec:\n  configurationRef: {name: tag-proof, namespace: %s}\n  volume_id: %s\n  key: "%s"\n  value: "%s"\n' \
  "$CGROUP" "$CVER" "$1" "$RUN" "$NS" "$VOL_ID" "$2" "$3"; }

# ---- 1: two at the same moment, on each resource ----------------------------------------------------------
{ tagcr "$RUN-n-cc" cost-center=cc-1042; echo ---; tagcr "$RUN-n-ow" owner=team-a;
  echo ---; itemcr "$RUN-c-cc" cost-center cc-1042; echo ---; itemcr "$RUN-c-ow" owner team-a; } | k apply -f - >/dev/null \
  || void "could not create the four CRs"
n_both() { has_tag cost-center=cc-1042 && has_tag owner=team-a; }
c_both() { has_kv cost-center=cc-1042 && has_kv owner=team-a; }
if wait_until 300 "both tags on the network" n_both; then ok "N1 two tags created at the same moment both arrive"; else bad "N1 network tags: $(tags_of | tr '\n' ' ')"; fi
if wait_until 300 "both keys on the volume" c_both; then ok "C1 two keys created at the same moment both arrive"; else bad "C1 volume metadata: $(meta_of | tr '\n' ' ')"; fi

# ---- 2: drift, repaired --------------------------------------------------------------------------------------
os network unset --tag owner=team-a "$NET_ID"
osp volume unset --property owner "$VOL_ID"
osp volume set --property cost-center=by-hand "$VOL_ID"
n_ow() { has_tag owner=team-a; }; c_ow() { has_kv owner=team-a; }; c_cc() { has_kv cost-center=cc-1042; }
if wait_until "$RESYNC_BOUND" "network owner tag back" n_ow; then ok "N2 a tag removed by hand comes back"; else bad "N2 network tags: $(tags_of | tr '\n' ' ')"; fi
if wait_until "$RESYNC_BOUND" "volume owner key back" c_ow; then ok "C2a a key removed by hand comes back"; else bad "C2a volume metadata: $(meta_of | tr '\n' ' ')"; fi
if wait_until "$RESYNC_BOUND" "volume cost-center put back" c_cc; then ok "C2b a value changed by hand is put back"; else bad "C2b volume metadata: $(meta_of | tr '\n' ' ')"; fi

# ---- 3: a value change, as the platform makes it -------------------------------------------------------------
tagcr "$RUN-n-cc2" cost-center=cc-2000 | k apply -f - >/dev/null
k delete neutrontag "$RUN-n-cc" --timeout=180s >/dev/null 2>&1 || bad "N3 deleting the old tag's CR did not finish in 180s"
k patch volumemetadataitem "$RUN-c-cc" --type=merge -p '{"spec":{"value":"cc-2000"}}' >/dev/null 2>&1 || bad "C3 the value patch was refused"
n_new() { has_tag cost-center=cc-2000 && ! has_tag cost-center=cc-1042; }; c_new() { has_kv cost-center=cc-2000; }
if wait_until 300 "network cost-center=cc-2000 only" n_new; then ok "N3 a value change leaves only the new tag"; else bad "N3 network tags: $(tags_of | tr '\n' ' ')"; fi
if wait_until 300 "volume cost-center=cc-2000" c_new; then ok "C3 a value change is applied in place"; else bad "C3 volume metadata: $(meta_of | tr '\n' ' ')"; fi

# ---- 4: deleting a CR removes only its own tag or key ----------------------------------------------------
k delete neutrontag "$RUN-n-ow" --timeout=180s >/dev/null 2>&1 || bad "N4 deleting the owner CR did not finish in 180s"
k delete volumemetadataitem "$RUN-c-ow" --timeout=180s >/dev/null 2>&1 || bad "C4 deleting the owner CR did not finish in 180s"
if [ "$(tags_of | tr '\n' ' ')" = "cost-center=cc-2000 team=blue " ]; then ok "N4 deleting a CR removed only its tag; the foreign tag is untouched"
else bad "N4 network tags: $(tags_of | tr '\n' ' ') (expected cost-center=cc-2000 team=blue)"; fi
if [ "$(meta_of | tr '\n' ' ')" = "cost-center=cc-2000 team=blue " ]; then ok "C4 deleting a CR removed only its key; the foreign key is untouched"
else bad "C4 volume metadata: $(meta_of | tr '\n' ' ') (expected cost-center=cc-2000 team=blue)"; fi

# ---- 5: the resource is gone first; the CR must still delete ---------------------------------------------
# The resource must really be gone before the CR is deleted, or the check would measure an ordinary delete.
NET_GONE=""; VOL_GONE=""
if os network delete "$NET_ID" >/dev/null 2>&1 && ! os network show "$NET_ID" -f value -c id >/dev/null 2>&1; then NET_GONE=$NET_ID; NET_ID=""; fi
osp volume delete "$VOL_ID" >/dev/null 2>&1
for i in $(seq 1 60); do osp volume show "$VOL_ID" -f value -c id >/dev/null 2>&1 || { VOL_GONE=$VOL_ID; VOL_ID=""; break; }; sleep 3; done
if [ -z "$NET_GONE" ]; then bad "N5 not measured: the network could not be deleted first"
elif k delete neutrontag "$RUN-n-cc2" --timeout=240s >/dev/null 2>&1; then ok "N5 a CR whose network is gone finishes deleting"
else bad "N5 deleting a CR after its network vanished hung for 240s"; fi
if [ -z "$VOL_GONE" ]; then bad "C5 not measured: the volume could not be deleted first"
elif k delete volumemetadataitem "$RUN-c-cc" --timeout=240s >/dev/null 2>&1; then ok "C5 a CR whose volume is gone finishes deleting"
else bad "C5 deleting a CR after its volume vanished hung for 240s"; fi

# ---- evidence ------------------------------------------------------------------------------------------------
k get events --field-selector involvedObject.kind=NeutronTag -o wide > "$OUT/events-neutrontag.txt" 2>&1 || true
k get events --field-selector involvedObject.kind=VolumeMetadataItem -o wide > "$OUT/events-volumemetadataitem.txt" 2>&1 || true
# The generated controllers are named rest-dynamic-controller-<release>-<kind>-controller-..., and the auth-bridges
# <release>-<chart>-auth-bridge-...: select both by the two release names (the 2026-12-24 run matched neither, so
# its logs were lost with the clean-up). The auth-bridge logs method, path and status only.
k get pods -o name | grep -E "$RN|$RC" | while read -r p; do echo "== $p"; k logs "$p" --all-containers --tail=600; done > "$OUT/controllers.log" 2>&1 || true
[ -s "$OUT/controllers.log" ] || echo "NOTE: no controller or auth-bridge log was found to keep" >> "$OUT/verdict.txt"
cleanup
echo "passed $pass, failed $fail" | tee -a "$OUT/verdict.txt"
[ "$fail" = 0 ] || exit 1
exit 0
