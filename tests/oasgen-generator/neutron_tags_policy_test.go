package oas2jsonschema

// LIVES HERE, RUNS THERE. Copy into
//   <oasgen-provider>/go/oasgen-provider/internal/tools/oas2jsonschema/
// (it uses cel-go, which that module already depends on) and run:
//   NEUTRON_RENDER=<helm template output>                                   \
//   NEUTRON_RENDER_NS=<same, with --set tagUniquenessPolicy.namespace=krateo-system> \
//   NEUTRON_RENDER_OFF=<same, with --set tagUniquenessPolicy.enabled=false> \
//     go test ./internal/tools/oas2jsonschema/ -run TestNeutronTagsPolicy -v
// See README.md. Measured with cel-go v0.29.2.
//
// THE QUESTION. Do the rendered ValidatingAdmissionPolicies refuse a second owner of one resource's tag set?
// The expressions are read out of the render (the bytes that ship) and evaluated by cel-go against fixtures:
//   - metadata.name == spec.<resource>_id is admitted, and any other name is refused with a message naming the rule;
//   - spec.<resource>_id cannot change on UPDATE, and a CREATE has no old object to compare;
//   - with tagUniquenessPolicy.namespace set, a CR in another namespace is refused;
//   - with tagUniquenessPolicy.enabled=false there is no policy at all, so the mismatched CR is admitted.
// WHAT THIS DOES NOT SHOW. It evaluates the CEL; it does not submit anything to an API server. That a second CR
// of the same name is AlreadyExists is Kubernetes' own rule for one name in one namespace; that the policy is
// admitted and enforced needs a cluster >= 1.30. The plural in matchConstraints is derived, not read from a CRD.
//
// CONTROL. The same policy with the name expression removed must ADMIT the mismatched CR, so the refusal
// above is shown to come from that expression and not from the harness.

import (
	"os"
	"strings"
	"testing"

	"github.com/google/cel-go/cel"
	sigsyaml "sigs.k8s.io/yaml"
)

type ntpPolicy struct {
	kind        string
	param       string
	resources   []string
	validations []map[string]interface{}
}

func ntpDocs(t *testing.T, env string) []map[string]interface{} {
	t.Helper()
	p := os.Getenv(env)
	if p == "" {
		t.Fatalf("VOID: %s is unset", env)
	}
	raw, err := os.ReadFile(p)
	if err != nil {
		t.Fatalf("VOID: %v", err)
	}
	var docs []map[string]interface{}
	for _, part := range strings.Split(string(raw), "\n---\n") {
		var d map[string]interface{}
		if err := sigsyaml.Unmarshal([]byte(part), &d); err != nil || len(d) == 0 {
			continue
		}
		docs = append(docs, d)
	}
	if len(docs) == 0 {
		t.Fatalf("VOID: %s holds no documents", env)
	}
	return docs
}

func ntpPolicies(docs []map[string]interface{}) map[string]ntpPolicy {
	out := map[string]ntpPolicy{}
	for _, d := range docs {
		if d["kind"] != "ValidatingAdmissionPolicy" {
			continue
		}
		md := d["metadata"].(map[string]interface{})
		name := md["name"].(string)
		spec := d["spec"].(map[string]interface{})
		var slug string
		for _, s := range []string{"network", "subnet", "router"} {
			if strings.HasSuffix(name, "-"+s+"-tags-one-owner") {
				slug = s
			}
		}
		if slug == "" {
			continue // not a tag kind's policy: the chart renders create-only policies too
		}
		p := ntpPolicy{param: slug + "_id"}
		rr := spec["matchConstraints"].(map[string]interface{})["resourceRules"].([]interface{})[0].(map[string]interface{})
		for _, r := range rr["resources"].([]interface{}) {
			p.resources = append(p.resources, r.(string))
		}
		for _, v := range spec["validations"].([]interface{}) {
			p.validations = append(p.validations, v.(map[string]interface{}))
		}
		out[slug] = p
	}
	return out
}

func ntpEval(t *testing.T, expr string, object, old map[string]interface{}) interface{} {
	t.Helper()
	env, err := cel.NewEnv(cel.Variable("object", cel.DynType), cel.Variable("oldObject", cel.DynType))
	if err != nil {
		t.Fatal(err)
	}
	ast, iss := env.Compile(expr)
	if iss.Err() != nil {
		t.Fatalf("expression does not compile: %q: %v", expr, iss.Err())
	}
	prg, err := env.Program(ast)
	if err != nil {
		t.Fatal(err)
	}
	var oldv interface{}
	if old != nil {
		oldv = old
	}
	v, _, err := prg.Eval(map[string]interface{}{"object": object, "oldObject": oldv})
	if err != nil {
		t.Fatalf("evaluating %q: %v", expr, err)
	}
	return v.Value()
}

func ntpCR(ns, name, param, id string) map[string]interface{} {
	return map[string]interface{}{
		"metadata": map[string]interface{}{"name": name, "namespace": ns},
		"spec":     map[string]interface{}{param: id, "tags": []interface{}{"env=prod"}},
	}
}

// admitted reports whether every validation passes, and the messages of those that do not.
func ntpAdmit(t *testing.T, p ntpPolicy, obj, old map[string]interface{}) (bool, []string) {
	var msgs []string
	for _, v := range p.validations {
		if ntpEval(t, v["expression"].(string), obj, old) != true {
			m, _ := v["message"].(string)
			if me, ok := v["messageExpression"].(string); ok {
				m, _ = ntpEval(t, me, obj, old).(string)
			}
			msgs = append(msgs, m)
		}
	}
	return len(msgs) == 0, msgs
}

const (
	ntpIDA = "11111111-1111-4111-8111-111111111111"
	ntpIDB = "22222222-2222-4222-8222-222222222222"
)

func TestNeutronTagsPolicy(t *testing.T) {
	pols := ntpPolicies(ntpDocs(t, "NEUTRON_RENDER"))
	for _, slug := range []string{"network", "subnet", "router"} {
		if _, ok := pols[slug]; !ok {
			t.Fatalf("no policy rendered for %s tags (got %d policies)", slug, len(pols))
		}
	}
	wantRes := map[string]string{"network": "neutronnetworktags", "subnet": "neutronsubnettags", "router": "neutronroutertags"}
	for slug, p := range pols {
		slug, p := slug, p
		t.Run(slug, func(t *testing.T) {
			if len(p.resources) != 1 || p.resources[0] != wantRes[slug] {
				t.Errorf("matchConstraints resources = %v, want [%s]", p.resources, wantRes[slug])
			}
			if ok, m := ntpAdmit(t, p, ntpCR("ns", ntpIDA, p.param, ntpIDA), nil); !ok {
				t.Errorf("name == id on CREATE must be admitted, refused: %v", m)
			}
			ok, m := ntpAdmit(t, p, ntpCR("ns", "my-tags", p.param, ntpIDA), nil)
			if ok {
				t.Errorf("name != id on CREATE must be refused")
			}
			if len(m) != 1 || !strings.Contains(m[0], "metadata.name must equal spec."+p.param) || !strings.Contains(m[0], ntpIDA) {
				t.Errorf("the refusal must name the rule and the id, got %v", m)
			}
			// UPDATE: the id may not change (name == old id, new id differs, so name != id as well; the
			// immutability rule is evaluated alone to show it holds by itself).
			imm := p.validations[1]["expression"].(string)
			if ntpEval(t, imm, ntpCR("ns", ntpIDA, p.param, ntpIDB), ntpCR("ns", ntpIDA, p.param, ntpIDA)) != false {
				t.Errorf("changing spec.%s on UPDATE must be refused", p.param)
			}
			if ntpEval(t, imm, ntpCR("ns", ntpIDA, p.param, ntpIDA), ntpCR("ns", ntpIDA, p.param, ntpIDA)) != true {
				t.Errorf("an UPDATE that keeps spec.%s must be admitted", p.param)
			}
			if ntpEval(t, imm, ntpCR("ns", ntpIDA, p.param, ntpIDA), nil) != true {
				t.Errorf("a CREATE has no old object and must pass the immutability rule")
			}
			if len(p.validations) != 2 {
				t.Errorf("without tagUniquenessPolicy.namespace there must be exactly 2 validations, got %d", len(p.validations))
			}

			// CONTROL: remove the name rule and the mismatched CR is admitted.
			c := p
			c.validations = p.validations[1:]
			if ok, _ := ntpAdmit(t, c, ntpCR("ns", "my-tags", p.param, ntpIDA), nil); !ok {
				t.Errorf("CONTROL: with the name rule removed the mismatched CR must be admitted, so the refusal comes from that rule")
			}
		})
	}
}

func TestNeutronTagsPolicyNamespace(t *testing.T) {
	for slug, p := range ntpPolicies(ntpDocs(t, "NEUTRON_RENDER_NS")) {
		if len(p.validations) != 3 {
			t.Fatalf("%s: with tagUniquenessPolicy.namespace set there must be 3 validations, got %d", slug, len(p.validations))
		}
		if ok, m := ntpAdmit(t, p, ntpCR("krateo-system", ntpIDA, p.param, ntpIDA), nil); !ok {
			t.Errorf("%s: the allowed namespace must be admitted, refused: %v", slug, m)
		}
		if ok, _ := ntpAdmit(t, p, ntpCR("other", ntpIDA, p.param, ntpIDA), nil); ok {
			t.Errorf("%s: another namespace must be refused", slug)
		}
	}
}

// CONTROL: the chart without the policy renders none, so nothing can refuse the mismatched CR.
func TestNeutronTagsPolicyOffRendersNone(t *testing.T) {
	if n := len(ntpPolicies(ntpDocs(t, "NEUTRON_RENDER_OFF"))); n != 0 {
		t.Fatalf("tagUniquenessPolicy.enabled=false must render no policy, got %d", n)
	}
}
