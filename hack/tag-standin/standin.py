#!/usr/bin/env python3
"""A stateful stand-in for the three OpenStack per-key tag APIs, for measuring the controllers without a cloud.

It answers exactly the upstream paths and codes the tag kinds use, and keeps state in memory:

  Neutron  /v2.0/{type}/{id}/tags/{tag}          PUT 201 | GET 204/404 | DELETE 204/404, and 500 on ANY method
                                                 when the resource itself is gone: measured on Neutron 2026.1
                                                 on 2026-12-24 (neutron/extensions/tagging.py _get_resource_info
                                                 returns EMPTY_RESOURCE_INFO, then supported_resources[None]
                                                 raises KeyError), although the api-ref says 404;
                                                 https://bugs.launchpad.net/neutron/+bug/2194082
           /v2.0/{type}?id=<id>&tags=<t1,t2>     GET 200 {"<type, - as _>": [{"id", "tags"}]}: the resources with
                                                 that id carrying ALL the listed tags (Neutron's filter splits
                                                 `tags` on ","); an empty list when none, also for a gone id
           /v2.0/{type}/{id}/tags                ANY -> 409 and logged (500 if the resource is gone): a whole-set
                                                 call is a FINDING here, because the per-tag kind must never
                                                 replace or clear the set
  Nova     [/v2.1[/<project>]]/servers/{id}/metadata/{key}   (the prefix is optional: a chart's paths are
  Cinder   [/v3[/<project>]]/volumes/{id}/metadata/{key}     relative to whatever endpoint it is given)
           PUT {"meta": {"<key>": "<value>"}} 200 (echoes it) | GET 200/404 | DELETE 204/404
           .../metadata (no key)                 ANY -> 409 and logged, for the same reason

A request on a resource that does not exist is a 404, as upstream answers it. The body of a metadata PUT must
carry exactly one key and it must equal the path's key (Nova's schema: minProperties 1, maxProperties 1), or 400.

Control endpoints (never called by a controller; the harness uses them):
  GET  /_state                  every resource and its tags/metadata, as JSON
  GET  /_log                    every request so far: [method, path, body, query]
  POST /_seed {"api": "neutron"|"nova"|"cinder", "type": "networks", "id": "...", "tags": [...] | "meta": {...}}
                                creates the resource (and its foreign tags or keys) as someone else would
  POST /_drop {"api": ..., "type": ..., "id": ...}         the resource disappears (deleted out of band)
  POST /_untag {"api": ..., "type": ..., "id": ..., "tag": ... | "key": ...}   one tag or key removed by hand
  POST /_set {"api": ..., "type": ..., "id": ..., "key": ..., "value": ...}    one key changed by hand

Standard library only; listens on PORT (default 8080).
"""
import json
import os
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOCK = threading.Lock()
# (api, type, id) -> {"tags": set()} for neutron, {"meta": dict} for nova/cinder
STATE = {}
LOG = []

NEUTRON_ONE = re.compile(r"^/v2\.0/([a-z-]+)/([^/]+)/tags/([^/]+)$")
NEUTRON_ALL = re.compile(r"^/v2\.0/([a-z-]+)/([^/]+)/tags$")
NEUTRON_LIST = re.compile(r"^/v2\.0/([a-z-]+)$")
NEUTRON_GONE = {"NeutronError": {"type": "HTTPInternalServerError", "message": "Request Failed: internal server error "
                                 "while processing your request.", "detail": "stand-in: Neutron 2026.1 answers 500 "
                                 "for a tag call on a deleted resource"}}
NOVA_ONE = re.compile(r"^(?:/v2\.1(?:/[^/]+)?)?/servers/([^/]+)/metadata/([^/]+)$")
NOVA_ALL = re.compile(r"^(?:/v2\.1(?:/[^/]+)?)?/servers/([^/]+)/metadata$")
CINDER_ONE = re.compile(r"^(?:/v3(?:/[^/]+)?)?/volumes/([^/]+)/metadata/([^/]+)$")
CINDER_ALL = re.compile(r"^(?:/v3(?:/[^/]+)?)?/volumes/([^/]+)/metadata$")


def _key(api, typ, rid):
    return (api, typ, rid)


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):  # the harness reads /_log; stderr stays quiet
        pass

    def _send(self, code, obj=None):
        body = b"" if obj is None else json.dumps(obj, sort_keys=True).encode()
        self.send_response(code)
        if obj is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _body(self):
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            # The controller sends a call without a body chunked. What is not read here stays on the kept-alive
            # connection and is taken for the start of the next request, which is then answered 400.
            raw = b""
            while True:
                size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if not size:
                    break
                raw += self.rfile.read(size)
                self.rfile.readline()
            while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                pass
        else:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
        if not raw:
            return None, ""
        try:
            return json.loads(raw), raw.decode("utf-8", "replace")
        except ValueError:
            return "unparseable", raw.decode("utf-8", "replace")

    def _handle(self, method):
        split = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(split.path)
        query = urllib.parse.parse_qs(split.query)
        body, raw = self._body()
        if not path.startswith("/_"):
            with LOCK:
                LOG.append([method, path, raw, split.query])
        with LOCK:
            return self._route(method, path, body, query)

    # ---- control ----------------------------------------------------------------------------------------
    def _control(self, method, path, body):
        if method == "GET" and path == "/_state":
            out = {}
            for (api, typ, rid), v in STATE.items():
                out["%s/%s/%s" % (api, typ, rid)] = (
                    sorted(v["tags"]) if api == "neutron" else dict(sorted(v["meta"].items())))
            return self._send(200, out)
        if method == "GET" and path == "/_log":
            return self._send(200, LOG)
        if method != "POST" or not isinstance(body, dict):
            return self._send(400, {"error": "control: POST a JSON object"})
        k = _key(body.get("api"), body.get("type"), body.get("id"))
        if path == "/_seed":
            if body.get("api") == "neutron":
                STATE[k] = {"tags": set(body.get("tags") or [])}
            else:
                STATE[k] = {"meta": dict(body.get("meta") or {})}
            return self._send(200, {"seeded": list(k)})
        if k not in STATE:
            return self._send(404, {"error": "control: no such resource %r" % (k,)})
        if path == "/_drop":
            del STATE[k]
            return self._send(200, {"dropped": list(k)})
        if path == "/_untag":
            if body.get("api") == "neutron":
                STATE[k]["tags"].discard(body.get("tag"))
            else:
                STATE[k]["meta"].pop(body.get("key"), None)
            return self._send(200, {"untagged": list(k)})
        if path == "/_set":
            STATE[k]["meta"][body.get("key")] = body.get("value")
            return self._send(200, {"set": list(k)})
        return self._send(404, {"error": "control: unknown %s" % path})

    # ---- the APIs ---------------------------------------------------------------------------------------
    def _route(self, method, path, body, query=None):
        if path.startswith("/_"):
            return self._control(method, path, body)
        m = NEUTRON_ONE.match(path)
        if m:
            k = _key("neutron", m.group(1), m.group(2))
            tag = m.group(3)
            if k not in STATE:
                return self._send(500, NEUTRON_GONE)
            tags = STATE[k]["tags"]
            if method == "PUT":
                if len(tag) > 255:
                    return self._send(400, {"NeutronError": {"message": "tag too long"}})
                if tag not in tags and len(tags) >= 50:
                    return self._send(400, {"NeutronError": {"message": "too many tags"}})
                tags.add(tag)
                return self._send(201)
            if method == "GET":
                return self._send(204) if tag in tags else self._send(404, {"NeutronError": {"type": "TagNotFound"}})
            if method == "DELETE":
                if tag not in tags:
                    return self._send(404, {"NeutronError": {"type": "TagNotFound"}})
                tags.discard(tag)
                return self._send(204)
            return self._send(405)
        m = NEUTRON_LIST.match(path)
        if m and method == "GET":
            typ = m.group(1)
            ids = (query or {}).get("id", [])
            want = set(t for v in (query or {}).get("tags", []) for t in v.split(",") if t)
            items = [{"id": rid, "tags": sorted(v["tags"])} for (api, t, rid), v in sorted(STATE.items())
                     if api == "neutron" and t == typ and (not ids or rid in ids) and want <= v["tags"]]
            return self._send(200, {typ.replace("-", "_"): items})
        m = NEUTRON_ALL.match(path)
        if m and _key("neutron", m.group(1), m.group(2)) not in STATE:
            return self._send(500, NEUTRON_GONE)
        if NEUTRON_ALL.match(path) or NOVA_ALL.match(path) or CINDER_ALL.match(path):
            return self._send(409, {"error": "stand-in: whole-set call refused; a per-key kind must never make it"})
        for rx, api, typ in ((NOVA_ONE, "nova", "servers"), (CINDER_ONE, "cinder", "volumes")):
            m = rx.match(path)
            if not m:
                continue
            k = _key(api, typ, m.group(1))
            key = m.group(2)
            if k not in STATE:
                return self._send(404, {"itemNotFound": {"code": 404, "message": "resource not found"}})
            meta = STATE[k]["meta"]
            if method == "PUT":
                inner = body.get("meta") if isinstance(body, dict) else None
                if not isinstance(inner, dict) or len(inner) != 1 or key not in inner:
                    return self._send(400, {"badRequest": {"code": 400,
                                                           "message": "body must be {\"meta\": {\"%s\": ...}}" % key}})
                value = inner[key]
                if not isinstance(value, str) or len(value) > 255:
                    return self._send(400, {"badRequest": {"code": 400, "message": "value must be a string <= 255"}})
                meta[key] = value
                return self._send(200, {"meta": {key: value}})
            if method == "GET":
                if key not in meta:
                    return self._send(404, {"itemNotFound": {"code": 404, "message": "metadata item not found"}})
                return self._send(200, {"meta": {key: meta[key]}})
            if method == "DELETE":
                if key not in meta:
                    return self._send(404, {"itemNotFound": {"code": 404, "message": "metadata item not found"}})
                del meta[key]
                return self._send(204)
            return self._send(405)
        return self._send(404, {"error": "stand-in: no such path"})

    def do_GET(self):
        self._handle("GET")

    def do_PUT(self):
        self._handle("PUT")

    def do_POST(self):
        self._handle("POST")

    def do_DELETE(self):
        self._handle("DELETE")

    def do_PATCH(self):
        self._handle("PATCH")


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), H).serve_forever()
