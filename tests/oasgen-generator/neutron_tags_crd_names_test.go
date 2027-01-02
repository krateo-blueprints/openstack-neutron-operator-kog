package render_test

// LIVES HERE, RUNS THERE. Copy into
//   <oasgen-provider>/go/oasgen-provider/internal/tools/render/
// and run:
//   NEUTRON_RENDER=<helm template output of this chart> \
//     go test ./internal/tools/render/ -run TestNeutronTagsPolicyMatchesGeneratedCRD -v
// See README.md. Measured at oasgen-provider 1.0.0.
//
// THE QUESTION. Does each tag kind's one-owner ValidatingAdmissionPolicy match the resource the generator really
// produces? A policy naming a plural, group or version the CRD does not serve is ADMITTED by the apiserver and
// matches nothing, so the guard would be absent with no error anywhere.
//
// HOW. It runs render.CRDs, the generation half of every RestDefinition reconcile (the same call the controller's
// apply path makes), on the RestDefinition and OpenAPI document read out of the helm render, and takes
// spec.group, spec.names.plural and the served versions from the generated CRD. The policy's
// matchConstraints.resourceRules must then name exactly that group and plural, and an apiVersions that is
// either "*" or contains every served version.
//
// CONTROLS. A policy naming the singular (`neutronnetworktag`), another group, or a version the CRD does not
// serve must FAIL the same assertion, so the assertion is shown able to refuse.

import (
	"context"
	"encoding/json"
	"os"
	"strings"
	"testing"

	definitionv1alpha1 "github.com/krateo-platformops/oasgen-provider/apis/restdefinitions/v1alpha1"
	"github.com/krateo-platformops/oasgen-provider/internal/tools/oas2jsonschema"
	"github.com/krateo-platformops/oasgen-provider/internal/tools/render"
	"github.com/stretchr/testify/require"
	"sigs.k8s.io/yaml"
)

// ntcMatches reports why a policy's first resource rule does not match the CRD ("" when it does).
func ntcMatches(rule map[string]interface{}, group, plural string, served []string) string {
	strs := func(k string) []string {
		var out []string
		for _, v := range rule[k].([]interface{}) {
			out = append(out, v.(string))
		}
		return out
	}
	if g := strs("apiGroups"); len(g) != 1 || g[0] != group {
		return "apiGroups " + strings.Join(g, ",") + " != " + group
	}
	if r := strs("resources"); len(r) != 1 || r[0] != plural {
		return "resources " + strings.Join(r, ",") + " != " + plural
	}
	vs := strs("apiVersions")
	if len(vs) == 1 && vs[0] == "*" {
		return ""
	}
	have := map[string]bool{}
	for _, v := range vs {
		have[v] = true
	}
	for _, s := range served {
		if !have[s] {
			return "apiVersions " + strings.Join(vs, ",") + " does not contain the served version " + s
		}
	}
	return ""
}

func TestNeutronTagsPolicyMatchesGeneratedCRD(t *testing.T) {
	p := os.Getenv("NEUTRON_RENDER")
	if p == "" {
		t.Fatal("VOID: NEUTRON_RENDER is unset; point it at the output of `helm template` for chart/")
	}
	raw, err := os.ReadFile(p)
	require.NoError(t, err, "VOID")
	var docs []map[string]interface{}
	for _, part := range strings.Split(string(raw), "\n---\n") {
		var d map[string]interface{}
		if err := yaml.Unmarshal([]byte(part), &d); err != nil || len(d) == 0 {
			continue
		}
		docs = append(docs, d)
	}

	policies := map[string]map[string]interface{}{} // by the resource kind lower-cased, from the rule itself
	var rules []map[string]interface{}
	for _, d := range docs {
		// The tag kinds' policies only: the chart renders create-only policies too.
		name, _ := d["metadata"].(map[string]interface{})["name"].(string)
		if d["kind"] == "ValidatingAdmissionPolicy" && strings.HasSuffix(name, "-tags-one-owner") {
			rr := d["spec"].(map[string]interface{})["matchConstraints"].(map[string]interface{})["resourceRules"].([]interface{})
			require.Len(t, rr, 1)
			rules = append(rules, rr[0].(map[string]interface{}))
		}
	}
	require.Len(t, rules, 3, "VOID: expected one policy per tag kind in the render")
	for _, r := range rules {
		policies[r["resources"].([]interface{})[0].(string)] = r
	}

	checked := 0
	for _, d := range docs {
		if d["kind"] != "RestDefinition" {
			continue
		}
		spec := d["spec"].(map[string]interface{})
		kind, _ := spec["resource"].(map[string]interface{})["kind"].(string)
		if !strings.HasSuffix(kind, "Tags") {
			continue
		}
		b, err := json.Marshal(d)
		require.NoError(t, err)
		cr := &definitionv1alpha1.RestDefinition{}
		require.NoError(t, json.Unmarshal(b, cr))

		parts := strings.Split(strings.TrimPrefix(spec["oasPath"].(string), "configmap://"), "/")
		var oas string
		for _, c := range docs {
			md, _ := c["metadata"].(map[string]interface{})
			if c["kind"] == "ConfigMap" && md["name"] == parts[1] {
				oas, _ = c["data"].(map[string]interface{})[parts[2]].(string)
			}
		}
		require.NotEmpty(t, oas, "VOID: no OAS for %s", kind)
		doc, err := oas2jsonschema.NewLibOASParser().Parse([]byte(oas))
		require.NoError(t, err)

		res, err := render.CRDs(context.Background(), cr, render.TargetGVK(cr, doc), oas2jsonschema.NewDocumentSet(doc), render.HasSecuritySchemes(doc))
		require.NoError(t, err, kind)
		crd := res.CRD
		require.NotNil(t, crd)
		group, plural := crd.Spec.Group, crd.Spec.Names.Plural
		var served []string
		for _, v := range crd.Spec.Versions {
			if v.Served {
				served = append(served, v.Name)
			}
		}
		require.NotEmpty(t, served, kind)
		t.Logf("%s: CRD %s.%s, served %v", kind, plural, group, served)

		rule, ok := policies[plural]
		require.True(t, ok, "%s: no policy rule names the generated plural %q (rules name %v)", kind, plural, func() []string {
			var k []string
			for r := range policies {
				k = append(k, r)
			}
			return k
		}())
		require.Empty(t, ntcMatches(rule, group, plural, served), "%s", kind)

		// CONTROLS: each wrong declaration must be refused by the same assertion.
		clone := func(mut func(map[string]interface{})) map[string]interface{} {
			c := map[string]interface{}{}
			for k, v := range rule {
				c[k] = v
			}
			mut(c)
			return c
		}
		singular := strings.TrimSuffix(plural, "s")
		require.NotEmpty(t, ntcMatches(clone(func(c map[string]interface{}) { c["resources"] = []interface{}{singular} }), group, plural, served),
			"CONTROL: the singular %q must not match", singular)
		require.NotEmpty(t, ntcMatches(clone(func(c map[string]interface{}) { c["apiGroups"] = []interface{}{"network.example.com"} }), group, plural, served),
			"CONTROL: another group must not match")
		require.NotEmpty(t, ntcMatches(clone(func(c map[string]interface{}) { c["apiVersions"] = []interface{}{"v1alpha1"} }), group, plural, served),
			"CONTROL: a version the CRD does not serve must not match")
		checked++
	}
	require.Equal(t, 3, checked, "VOID: expected to check 3 tag kinds")
}
