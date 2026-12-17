package oas2jsonschema

// LIVES HERE, RUNS THERE. Copy into
//   <oasgen-provider>/go/oasgen-provider/internal/tools/oas2jsonschema/
// and run:
//   NEUTRON_RENDER=<helm template output of this chart> \
//     go test ./internal/tools/oas2jsonschema/ -run TestNeutronTagsSpec -v
// See README.md. Measured at oasgen-provider 1.0.0.
//
// THE QUESTION. Do the Neutron*Tags kinds reach the generated CRD schema with the fields and constraints
// the controller's drift comparison and the apiserver depend on?
//   spec.<param>  a required string (the path parameter, kept in the spec by the self-referential mapping)
//   spec.tags     an array of strings, required, uniqueItems, 1..50 items, each 1..255 characters
//   status.tags   the observed set
// uniqueItems matters twice: the controller compares such an array as a multiset (so order is not drift),
// and crdgen turns it into x-kubernetes-list-type: set.
//
// THE CONTROL. The same document with the create and update verbs removed has no request body to build the
// spec from, so spec.tags must DISAPPEAR. If it did not, the assertions above would be reading something
// other than what the verbs declare.

import (
	"encoding/json"
	"os"
	"strings"
	"testing"

	sigsyaml "sigs.k8s.io/yaml"
)

func ntgRender(t *testing.T) []map[string]interface{} {
	t.Helper()
	p := os.Getenv("NEUTRON_RENDER")
	if p == "" {
		t.Fatal("VOID: NEUTRON_RENDER is unset; point it at the output of `helm template` for chart/")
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
		t.Fatal("VOID: the render holds no documents")
	}
	return docs
}

func ntgStr(m map[string]interface{}, k string) string { s, _ := m[k].(string); return s }

func ntgGenerate(t *testing.T, docs []map[string]interface{}, kind string, dropWrites bool) (spec, status map[string]interface{}) {
	t.Helper()
	for _, d := range docs {
		if ntgStr(d, "kind") != "RestDefinition" {
			continue
		}
		sp, _ := d["spec"].(map[string]interface{})
		res, _ := sp["resource"].(map[string]interface{})
		if ntgStr(res, "kind") != kind {
			continue
		}
		parts := strings.Split(strings.TrimPrefix(ntgStr(sp, "oasPath"), "configmap://"), "/")
		var oas string
		for _, c := range docs {
			md, _ := c["metadata"].(map[string]interface{})
			if ntgStr(c, "kind") == "ConfigMap" && ntgStr(md, "name") == parts[1] {
				data, _ := c["data"].(map[string]interface{})
				oas = ntgStr(data, parts[2])
			}
		}
		if oas == "" {
			t.Fatalf("VOID: no OAS for %s", kind)
		}
		var verbs []Verb
		raw, _ := res["verbsDescription"].([]interface{})
		for _, r := range raw {
			vm := r.(map[string]interface{})
			v := Verb{Action: ntgStr(vm, "action"), Method: ntgStr(vm, "method"), Path: ntgStr(vm, "path")}
			if dropWrites && (v.Action == "create" || v.Action == "update") {
				continue
			}
			rfm, _ := vm["requestFieldMapping"].([]interface{})
			for _, e := range rfm {
				em := e.(map[string]interface{})
				v.FieldMapping = append(v.FieldMapping, FieldMappingEntry{InPath: ntgStr(em, "inPath"), InCustomResource: ntgStr(em, "inCustomResource")})
			}
			verbs = append(verbs, v)
		}
		var asf []string
		for _, f := range res["additionalStatusFields"].([]interface{}) {
			asf = append(asf, f.(string))
		}
		doc, err := NewLibOASParser().Parse([]byte(oas))
		if err != nil {
			t.Fatalf("VOID: %v", err)
		}
		g := NewOASSchemaGenerator(doc, DefaultGeneratorConfig(), &ResourceConfig{Verbs: verbs, AdditionalStatusFields: asf})
		out, err := g.Generate()
		if err != nil {
			t.Fatalf("VOID: generate %s: %v", kind, err)
		}
		if err := json.Unmarshal(out.SpecSchema, &spec); err != nil {
			t.Fatalf("VOID: %v", err)
		}
		_ = json.Unmarshal(out.StatusSchema, &status)
		return spec, status
	}
	t.Fatalf("VOID: no RestDefinition with kind %s in the render", kind)
	return nil, nil
}

func ntgProps(m map[string]interface{}) map[string]interface{} {
	p, _ := m["properties"].(map[string]interface{})
	return p
}

func TestNeutronTagsSpec(t *testing.T) {
	docs := ntgRender(t)
	for kind, param := range map[string]string{
		"NeutronNetworkTags": "network_id",
		"NeutronSubnetTags":  "subnet_id",
		"NeutronRouterTags":  "router_id",
	} {
		kind, param := kind, param
		t.Run(kind, func(t *testing.T) {
			spec, status := ntgGenerate(t, docs, kind, false)

			p := ntgProps(spec)
			if pm, _ := p[param].(map[string]interface{}); pm == nil || pm["type"] != "string" {
				t.Errorf("spec.%s must be a string, got %v", param, p[param])
			}
			required := map[string]bool{}
			for _, r := range spec["required"].([]interface{}) {
				required[r.(string)] = true
			}
			for _, f := range []string{param, "tags"} {
				if !required[f] {
					t.Errorf("spec.%s must be required, required=%v", f, spec["required"])
				}
			}
			tags, _ := p["tags"].(map[string]interface{})
			if tags == nil {
				t.Fatalf("spec.tags is absent: properties=%v", p)
			}
			if tags["type"] != "array" || tags["uniqueItems"] != true {
				t.Errorf("spec.tags must be a uniqueItems array, got %v", tags)
			}
			if tags["minItems"] != float64(1) || tags["maxItems"] != float64(50) {
				t.Errorf("spec.tags must be 1..50 items, got minItems=%v maxItems=%v", tags["minItems"], tags["maxItems"])
			}
			items, _ := tags["items"].(map[string]interface{})
			if items["type"] != "string" || items["minLength"] != float64(1) || items["maxLength"] != float64(255) {
				t.Errorf("spec.tags items must be strings of 1..255 characters, got %v", items)
			}
			if st, _ := ntgProps(status)["tags"].(map[string]interface{}); st == nil || st["type"] != "array" {
				t.Errorf("status.tags must be the observed array, got %v", ntgProps(status)["tags"])
			}

			// CONTROL: no create/update body, no spec.tags.
			cspec, _ := ntgGenerate(t, docs, kind, true)
			if _, has := ntgProps(cspec)["tags"]; has {
				t.Errorf("CONTROL: spec.tags is present with create and update removed, so the assertions above read something other than the verbs' bodies")
			}
		})
	}
}
