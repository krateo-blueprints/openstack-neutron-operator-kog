package restResources

// LIVES HERE, RUNS THERE. Copy into
//   <oasgen-provider>/go/rest-dynamic-controller/internal/controllers/
// and run (no cluster, no kind):
//   NEUTRON_RENDER=<helm template output of this chart> \
//     go test ./internal/controllers/ -run 'TestNeutronTags' -v
// See README.md. Measured at oasgen-provider 1.0.0.
//
// THE QUESTION. Does a Neutron*Tags CR, reconciled by the REAL rest-dynamic-controller handler (Observe,
// Create, Update, Delete, the real client, the real drift comparison) against a stub that implements
// Neutron's tag semantics, converge in the right direction, send the right request, and report drift
// exactly when the tag SET differs?
//
// WHAT IS REAL AND WHAT IS NOT. Real: the RestDefinition and the OpenAPI document, read out of the helm
// render (the bytes that ship), and every line of the controller under test. Stubbed: Neutron itself.
// The stub follows neutron/extensions/tagging.py at stable/2026.1: GET .../tags answers 200 {"tags": [...]}
// for an existing resource (an empty set included) and 404 for an unknown one; PUT .../tags with
// {"tags": [...]} REPLACES the set (TagPlugin.update_tags) and answers 200 with the new set; DELETE .../tags
// removes all of them with 204. It does not model Keystone, policy or the 50-tag limit. Whether a real
// Neutron behaves as the stub does is NOT established here -- that needs a live Neutron.
//
// CONTROLS. Each mutates exactly one declaration and demands the verdict MOVE, because an arm that agrees
// with its own control proves only that the instrument cannot see the difference:
//   - without `uniqueItems: true` on the update body, a reordered but identical set is reported as drift;
//   - without the get's notFoundBody, an emptied set is reported as "exists", and `create` is unreachable.

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"sort"
	"strings"
	"sync"
	"testing"

	"github.com/krateo-platformops/plumbing/kubeutil/event"
	getter "github.com/krateo-platformops/rest-dynamic-controller/internal/tools/definitiongetter"
	"github.com/krateo-platformops/rest-dynamic-controller/internal/tools/hostpolicy"
	"github.com/krateo-platformops/unstructured-runtime/pkg/logging"
	"github.com/stretchr/testify/require"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/client-go/dynamic/fake"
	sigsyaml "sigs.k8s.io/yaml"
)

const ntGroup = "network.openstack.krateo.io"

// ntPluralizer maps the Neutron*Tags kinds to a GVR the fake dynamic client serves.
type ntPluralizer struct{}

func (ntPluralizer) GVKtoGVR(gvk schema.GroupVersionKind) (schema.GroupVersionResource, error) {
	return schema.GroupVersionResource{Group: gvk.Group, Version: gvk.Version, Resource: strings.ToLower(gvk.Kind) + "s"}, nil
}

// ntRender reads NEUTRON_RENDER: the multi-document output of `helm template` for this chart.
func ntRender(t *testing.T) []map[string]interface{} {
	t.Helper()
	p := os.Getenv("NEUTRON_RENDER")
	if p == "" {
		t.Fatal("VOID: NEUTRON_RENDER is unset; point it at the output of `helm template` for chart/")
	}
	raw, err := os.ReadFile(p)
	require.NoError(t, err, "VOID: cannot read the render")
	var docs []map[string]interface{}
	for _, part := range strings.Split(string(raw), "\n---\n") {
		var d map[string]interface{}
		if err := sigsyaml.Unmarshal([]byte(part), &d); err != nil || len(d) == 0 {
			continue
		}
		docs = append(docs, d)
	}
	require.NotEmpty(t, docs, "VOID: the render holds no documents")
	return docs
}

// ntDefinition is one rendered Neutron*Tags RestDefinition plus the OpenAPI document it points at.
type ntDefinition struct {
	kind     string
	resource getter.Resource
	oas      string
	param    string // the path parameter, e.g. network_id
	plural   string // the Neutron collection, e.g. networks
}

func ntFind(t *testing.T, docs []map[string]interface{}, kind string) ntDefinition {
	t.Helper()
	for _, d := range docs {
		if d["kind"] != "RestDefinition" {
			continue
		}
		spec, _ := d["spec"].(map[string]interface{})
		res, _ := spec["resource"].(map[string]interface{})
		if res["kind"] != kind {
			continue
		}
		b, err := json.Marshal(res)
		require.NoError(t, err)
		var r getter.Resource
		require.NoError(t, json.Unmarshal(b, &r))

		// oasPath: configmap://<ns>/<name>/<key>
		oasPath, _ := spec["oasPath"].(string)
		parts := strings.Split(strings.TrimPrefix(oasPath, "configmap://"), "/")
		require.Len(t, parts, 3, "oasPath %q", oasPath)
		for _, c := range docs {
			if c["kind"] != "ConfigMap" {
				continue
			}
			md, _ := c["metadata"].(map[string]interface{})
			if md["name"] != parts[1] {
				continue
			}
			data, _ := c["data"].(map[string]interface{})
			oas, _ := data[parts[2]].(string)
			require.NotEmpty(t, oas, "the ConfigMap %s carries no %s", parts[1], parts[2])
			def := ntDefinition{kind: kind, resource: r, oas: oas}
			for _, v := range r.VerbsDescription {
				if v.Action == "get" {
					// /v2.0/<plural>/{<param>}/tags
					segs := strings.Split(strings.Trim(v.Path, "/"), "/")
					def.plural = segs[1]
					def.param = strings.Trim(segs[2], "{}")
				}
			}
			require.NotEmpty(t, def.param, "no get verb on %s", kind)
			return def
		}
	}
	t.Fatalf("VOID: no RestDefinition with kind %s in the render", kind)
	return ntDefinition{}
}

// ntRequest is one request the stub saw.
type ntRequest struct {
	method, path, contentType, body string
}

// ntNeutron is the stub: tag sets per resource id, for ONE collection.
type ntNeutron struct {
	mu       sync.Mutex
	plural   string
	oas      string
	tags     map[string][]string
	requests []ntRequest
	srv      *http.Server
	url      string
}

func ntStart(t *testing.T, plural, oas string) *ntNeutron {
	t.Helper()
	// Not loopback: the controller's host policy refuses 127.0.0.0/8 unconditionally and nothing an
	// operator can write relaxes it, so the stub has to listen on a real interface address.
	addrs, err := net.InterfaceAddrs()
	require.NoError(t, err)
	var ip string
	for _, a := range addrs {
		if n, ok := a.(*net.IPNet); ok && n.IP.To4() != nil && !n.IP.IsLoopback() && !n.IP.IsLinkLocalUnicast() {
			ip = n.IP.String()
			break
		}
	}
	if ip == "" {
		t.Fatal("VOID: this host has no non-loopback IPv4 address for the stub to listen on")
	}
	l, err := net.Listen("tcp", ip+":0")
	require.NoError(t, err)
	s := &ntNeutron{plural: plural, tags: map[string][]string{}, url: "http://" + l.Addr().String()}
	s.oas = oas
	mux := http.NewServeMux()
	mux.HandleFunc("/", s.serve)
	s.srv = &http.Server{Handler: mux}
	go func() { _ = s.srv.Serve(l) }()
	t.Cleanup(func() { _ = s.srv.Close() })
	return s
}

func (s *ntNeutron) seed(id string, tags []string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.tags[id] = append([]string(nil), tags...)
}

func (s *ntNeutron) get(id string) ([]string, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	v, ok := s.tags[id]
	return append([]string(nil), v...), ok
}

func (s *ntNeutron) seen() []ntRequest {
	s.mu.Lock()
	defer s.mu.Unlock()
	return append([]ntRequest(nil), s.requests...)
}

func (s *ntNeutron) writes() []ntRequest {
	var out []ntRequest
	for _, r := range s.seen() {
		if r.method != http.MethodGet {
			out = append(out, r)
		}
	}
	return out
}

func (s *ntNeutron) serve(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path == "/oas.yaml" {
		_, _ = io.WriteString(w, s.oas)
		return
	}
	body, _ := io.ReadAll(r.Body)
	s.mu.Lock()
	defer s.mu.Unlock()
	s.requests = append(s.requests, ntRequest{r.Method, r.URL.Path, r.Header.Get("Content-Type"), string(body)})

	// /v2.0/<plural>/<id>/tags
	segs := strings.Split(strings.Trim(r.URL.Path, "/"), "/")
	if len(segs) != 4 || segs[0] != "v2.0" || segs[1] != s.plural || segs[3] != "tags" {
		http.NotFound(w, r)
		return
	}
	id := segs[2]
	cur, exists := s.tags[id]
	if !exists {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusNotFound)
		_, _ = io.WriteString(w, `{"NeutronError": {"type": "TagResourceNotFound", "message": "not found"}}`)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	switch r.Method {
	case http.MethodGet:
		_ = json.NewEncoder(w).Encode(map[string]interface{}{"tags": ntOrNil(cur)})
	case http.MethodPut:
		var in struct {
			Tags []string `json:"tags"`
		}
		if err := json.Unmarshal(body, &in); err != nil || in.Tags == nil {
			w.WriteHeader(http.StatusBadRequest) // validate_tags: "Invalid tags body"
			return
		}
		seen := map[string]bool{}
		for _, tg := range in.Tags {
			if seen[tg] {
				w.WriteHeader(http.StatusBadRequest) // list_of_unique_strings
				return
			}
			seen[tg] = true
		}
		s.tags[id] = in.Tags
		_ = json.NewEncoder(w).Encode(map[string]interface{}{"tags": ntOrNil(in.Tags)})
	case http.MethodDelete:
		s.tags[id] = nil
		w.WriteHeader(http.StatusNoContent)
	default:
		w.WriteHeader(http.StatusMethodNotAllowed)
	}
}

func ntOrNil(v []string) []string {
	if v == nil {
		return []string{}
	}
	return v
}

// ntInfoGetter hands the controller the REAL rendered resource, pointed at the stub.
type ntInfoGetter struct {
	info *getter.Info
}

func (g ntInfoGetter) Get(*unstructured.Unstructured) (*getter.Info, error) { return g.info, nil }

type ntHarness struct {
	h   *handler
	dyn *fake.FakeDynamicClient
	gvr schema.GroupVersionResource
	srv *ntNeutron
	def ntDefinition
}

func ntNew(t *testing.T, def ntDefinition, oas string) *ntHarness {
	t.Helper()
	srv := ntStart(t, def.plural, oas)
	info := &getter.Info{URL: srv.url + "/oas.yaml", ServerURL: srv.url, Resource: def.resource}
	gvk := schema.GroupVersionKind{Group: ntGroup, Version: "v2-0", Kind: def.kind}
	gvr, err := ntPluralizer{}.GVKtoGVR(gvk)
	require.NoError(t, err)
	dyn := fake.NewSimpleDynamicClientWithCustomListKinds(runtime.NewScheme(),
		map[schema.GroupVersionResource]string{gvr: def.kind + "List"})
	return &ntHarness{
		h: &handler{
			pluralizer:        ntPluralizer{},
			logger:            logging.NewNopLogger(),
			dynamicClient:     dyn,
			swaggerInfoGetter: ntInfoGetter{info: info},
			eventRecorder:     event.NewNopRecorder(),
			hostPolicyCfg:     hostpolicy.Config{AllowAnyHost: true},
		},
		dyn: dyn, gvr: gvr, srv: srv, def: def,
	}
}

// cr creates the custom resource: spec.<param> = id, spec.tags = tags.
func (n *ntHarness) cr(t *testing.T, id string, tags []string) *unstructured.Unstructured {
	t.Helper()
	ts := make([]interface{}, 0, len(tags))
	for _, tg := range tags {
		ts = append(ts, tg)
	}
	u := &unstructured.Unstructured{Object: map[string]interface{}{
		"apiVersion": ntGroup + "/v2-0",
		"kind":       n.def.kind,
		"metadata":   map[string]interface{}{"name": "tags-" + id, "namespace": "default", "generation": int64(1)},
		"spec": map[string]interface{}{
			n.def.param: id,
			"tags":      ts,
		},
	}}
	_, err := n.dyn.Resource(n.gvr).Namespace("default").Create(context.Background(), u, metav1.CreateOptions{})
	require.NoError(t, err)
	got, err := n.dyn.Resource(n.gvr).Namespace("default").Get(context.Background(), u.GetName(), metav1.GetOptions{})
	require.NoError(t, err)
	return got
}

func ntSorted(v []string) []string {
	o := append([]string(nil), v...)
	sort.Strings(o)
	return o
}

func ntBodyTags(t *testing.T, body string) []string {
	t.Helper()
	var in struct {
		Tags []string `json:"tags"`
	}
	require.NoError(t, json.Unmarshal([]byte(body), &in), body)
	return in.Tags
}

// ntKinds are the three kinds this chart ships, so every arm runs against all of them.
var ntKinds = []string{"NeutronNetworkTags", "NeutronSubnetTags", "NeutronRouterTags"}

func ntEach(t *testing.T, fn func(t *testing.T, def ntDefinition)) {
	docs := ntRender(t)
	for _, k := range ntKinds {
		k := k
		t.Run(k, func(t *testing.T) { fn(t, ntFind(t, docs, k)) })
	}
}

func ntObserve(t *testing.T, n *ntHarness, mg *unstructured.Unstructured) (exists, upToDate bool) {
	t.Helper()
	obs, err := n.h.Observe(context.Background(), mg)
	require.NoError(t, err)
	return obs.ResourceExists, obs.ResourceUpToDate
}

// Same members, different order: not drift, and nothing is written.
func TestNeutronTagsReorderedSetIsNotDrift(t *testing.T) {
	ntEach(t, func(t *testing.T, def ntDefinition) {
		n := ntNew(t, def, ntRenderOAS(def))
		n.srv.seed("r1", []string{"team=blue", "env=prod", "tier=web"})
		mg := n.cr(t, "r1", []string{"env=prod", "tier=web", "team=blue"})

		exists, upToDate := ntObserve(t, n, mg)
		require.True(t, exists)
		require.True(t, upToDate, "the same set in another order must not be drift")
		require.Empty(t, n.srv.writes(), "no write may be sent when nothing differs")
	})
}

// CONTROL for the arm above: without uniqueItems the same two sets compare positionally and DO differ.
// If this passed with the declaration still present, the arm above would prove nothing.
func TestNeutronTagsControlWithoutUniqueItemsReorderIsDrift(t *testing.T) {
	ntEach(t, func(t *testing.T, def ntDefinition) {
		mutated := strings.ReplaceAll(def.oas, "uniqueItems: true", "")
		require.NotEqual(t, def.oas, mutated, "CONTROL VOID: the OAS declares no uniqueItems to remove")
		n := ntNew(t, def, ntRenderOASFrom(def, mutated))
		n.srv.seed("r1", []string{"team=blue", "env=prod", "tier=web"})
		mg := n.cr(t, "r1", []string{"env=prod", "tier=web", "team=blue"})

		exists, upToDate := ntObserve(t, n, mg)
		require.True(t, exists)
		require.False(t, upToDate, "CONTROL: positionally compared, a reordered set must read as drift")
	})
}

// The drift cases: each differs from the spec in a different way, each must be detected, and the one
// Update must send exactly the spec's set, as a bare {"tags": [...]} body, and leave the remote equal to it.
func TestNeutronTagsDriftIsDetectedAndRestored(t *testing.T) {
	spec := []string{"env=prod", "team=blue"}
	cases := []struct {
		name   string
		remote []string
	}{
		{"a tag was added out of band", []string{"env=prod", "team=blue", "owner=someone"}},
		{"a tag was removed", []string{"env=prod"}},
		{"a value was changed", []string{"env=dev", "team=blue"}},
		{"a tag was replaced by another", []string{"env=prod", "team=red"}},
	}
	ntEach(t, func(t *testing.T, def ntDefinition) {
		for _, c := range cases {
			c := c
			t.Run(c.name, func(t *testing.T) {
				n := ntNew(t, def, ntRenderOAS(def))
				n.srv.seed("r1", c.remote)
				mg := n.cr(t, "r1", spec)

				exists, upToDate := ntObserve(t, n, mg)
				require.True(t, exists)
				require.False(t, upToDate, "remote %v differs from the spec %v and must read as drift", c.remote, spec)

				require.NoError(t, n.h.Update(context.Background(), mg))

				w := n.srv.writes()
				require.Len(t, w, 1, "exactly one write: %+v", w)
				require.Equal(t, http.MethodPut, w[0].method)
				require.Equal(t, fmt.Sprintf("/v2.0/%s/r1/tags", def.plural), w[0].path)
				require.Contains(t, w[0].contentType, "application/json")
				require.Equal(t, ntSorted(spec), ntSorted(ntBodyTags(t, w[0].body)), "the body is the whole desired set")
				var raw map[string]interface{}
				require.NoError(t, json.Unmarshal([]byte(w[0].body), &raw))
				require.Len(t, raw, 1, "the body is {\"tags\": [...]} and nothing else (no %s): %s", def.param, w[0].body)

				got, _ := n.srv.get("r1")
				require.Equal(t, ntSorted(spec), ntSorted(got))

				exists, upToDate = ntObserve(t, n, mg)
				require.True(t, exists)
				require.True(t, upToDate, "after the update the set must read as converged")
			})
		}
	})
}

// A resource whose tags were all removed: the get answers 200 with an empty set, notFoundBody reports
// "absent", and CREATE restores the set.
func TestNeutronTagsEmptiedSetIsRecreated(t *testing.T) {
	spec := []string{"env=prod", "team=blue"}
	ntEach(t, func(t *testing.T, def ntDefinition) {
		n := ntNew(t, def, ntRenderOAS(def))
		n.srv.seed("r1", nil)
		mg := n.cr(t, "r1", spec)

		exists, _ := ntObserve(t, n, mg)
		require.False(t, exists, "an empty remote set is absent, so create runs")

		require.NoError(t, n.h.Create(context.Background(), mg))
		w := n.srv.writes()
		require.Len(t, w, 1)
		require.Equal(t, http.MethodPut, w[0].method)
		require.Equal(t, fmt.Sprintf("/v2.0/%s/r1/tags", def.plural), w[0].path)
		require.Equal(t, ntSorted(spec), ntSorted(ntBodyTags(t, w[0].body)))

		mg2, err := n.dyn.Resource(n.gvr).Namespace("default").Get(context.Background(), mg.GetName(), metav1.GetOptions{})
		require.NoError(t, err)
		exists, upToDate := ntObserve(t, n, mg2)
		require.True(t, exists)
		require.True(t, upToDate)
	})
}

// CONTROL for the arm above: with the notFoundBody removed, an emptied set is "exists, not up to date" --
// the update path, not create. The verdict has to move, or the predicate is not what routes this case.
func TestNeutronTagsControlWithoutNotFoundBodyEmptyIsExists(t *testing.T) {
	ntEach(t, func(t *testing.T, def ntDefinition) {
		d := def
		d.resource = def.resource
		d.resource.VerbsDescription = append([]getter.VerbsDescription(nil), def.resource.VerbsDescription...)
		stripped := false
		for i := range d.resource.VerbsDescription {
			if d.resource.VerbsDescription[i].Action == "get" && d.resource.VerbsDescription[i].NotFoundBody != nil {
				d.resource.VerbsDescription[i].NotFoundBody = nil
				stripped = true
			}
		}
		require.True(t, stripped, "CONTROL VOID: the get verb declares no notFoundBody to remove")
		n := ntNew(t, d, ntRenderOAS(def))
		n.srv.seed("r1", nil)
		mg := n.cr(t, "r1", []string{"env=prod"})
		exists, upToDate := ntObserve(t, n, mg)
		require.True(t, exists, "CONTROL: without the predicate an empty set is a present resource")
		require.False(t, upToDate)
	})
}

// Deleting the CR removes the tags and the controller then observes it gone; a resource that no longer
// exists at all is gone too.
func TestNeutronTagsDeleteClearsTheSetAndReadsAsGone(t *testing.T) {
	ntEach(t, func(t *testing.T, def ntDefinition) {
		n := ntNew(t, def, ntRenderOAS(def))
		n.srv.seed("r1", []string{"env=prod", "team=blue"})
		mg := n.cr(t, "r1", []string{"env=prod", "team=blue"})

		exists, upToDate := ntObserve(t, n, mg)
		require.True(t, exists && upToDate)

		require.NoError(t, n.h.Delete(context.Background(), mg))
		w := n.srv.writes()
		require.Len(t, w, 1)
		require.Equal(t, http.MethodDelete, w[0].method)
		require.Equal(t, fmt.Sprintf("/v2.0/%s/r1/tags", def.plural), w[0].path)

		exists, _ = ntObserve(t, n, mg)
		require.False(t, exists, "after DELETE .../tags the set is empty, which reads as absent")

		// The parent itself gone: the stub answers 404, which is absent too.
		gone := n.cr(t, "no-such-id", []string{"env=prod"})
		exists, _ = ntObserve(t, n, gone)
		require.False(t, exists, "a 404 on the resource is absent")
	})
}

// ntRenderOAS returns the document to serve: the rendered one, with its server pointed at the stub by
// the controller's ServerURL override (so the document itself is served unmodified).
func ntRenderOAS(def ntDefinition) string { return def.oas }

func ntRenderOASFrom(_ ntDefinition, oas string) string { return oas }
