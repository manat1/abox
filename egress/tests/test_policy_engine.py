import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "proxy"))

import policy_engine as pe  # noqa: E402


def policy(*rules, default="deny"):
    return pe.Policy({"default_action": default, "rules": list(rules)})


def req(method="GET", url_path="/", host="api.example.com", query=(), body=None, headers=(), client="vm1", groups=(),
        port=443):
    return pe.Request(
        client=client,
        groups=frozenset(groups),
        method=method,
        scheme="https",
        host=host,
        port=port,
        path=url_path,
        query=list(query),
        headers=list(headers),
        body=body,
    )


def test_example_policy_is_valid():
    p = pe.load_policy(ROOT.parent / "policy" / "policy.yaml")
    assert p.default_action == "deny"
    pe.load_clients(ROOT.parent / "policy" / "examples" / "clients.yaml")


def _write(tmp_path, files: dict[str, str]):
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    return pe.load_policy(tmp_path / "policy.yaml")


ALLOW_EXAMPLE = "rules:\n  - {name: %s, match: {hosts: [api.example.com]}, action: %s}\n"


def test_include_order_and_main_rules_first(tmp_path):
    p = _write(tmp_path, {
        "policy.yaml": "rules:\n  - {name: guard, match: {methods: [DELETE]}, action: deny}\n"
                       "include: [a.yaml, b.yaml]\n",
        "a.yaml": ALLOW_EXAMPLE % ("a-deny", "deny"),
        "b.yaml": ALLOW_EXAMPLE % ("b-allow", "allow"),
    })
    assert [r.name for r in p.rules] == ["guard", "a-deny", "b-allow"]
    assert [f.name for f in p.files] == ["a.yaml", "b.yaml"]
    assert p.evaluate(req("GET")).rule == "a-deny"
    assert p.evaluate(req("DELETE")).rule == "guard"


def test_include_box_scope_cannot_be_widened(tmp_path):
    p = _write(tmp_path, {
        "policy.yaml": "include: [{file: box.yaml, box: box1}]\n",
        # The rule names another box's client: the scope still restricts it to box1.
        "box.yaml": "rules:\n  - {name: r, clients: [box1.claude, box2.claude], "
                    "match: {hosts: [api.example.com]}, action: allow}\n",
    })
    assert p.evaluate(req(client="box1.claude")).allowed
    assert not p.evaluate(req(client="box2.claude")).allowed
    assert not p.evaluate(req(client="box1x.claude")).allowed


def test_include_box_scope_matches_all_box_identities(tmp_path):
    p = _write(tmp_path, {
        "policy.yaml": "include: [{file: box.yaml, box: box1}]\n",
        "box.yaml": ALLOW_EXAMPLE % ("r", "allow"),
    })
    for client in ("box1.system", "box1.docker", "box1.copilot"):
        assert p.evaluate(req(client=client)).allowed
    assert not p.evaluate(req(client="box2.copilot")).allowed
    assert not p.evaluate(req(client="box1")).allowed


def test_include_group_scope(tmp_path):
    p = _write(tmp_path, {
        "policy.yaml": "include: [{file: c.yaml, groups: [copilot]}]\n",
        "c.yaml": ALLOW_EXAMPLE % ("r", "allow"),
    })
    assert p.evaluate(req(groups=frozenset({"copilot"}))).allowed
    assert not p.evaluate(req(groups=frozenset({"claude"}))).allowed


def test_include_optional_missing_file(tmp_path):
    p = _write(tmp_path, {"policy.yaml": "include: [{file: box.yaml, box: b, optional: true}]\n"})
    assert p.rules == [] and [f.name for f in p.files] == ["box.yaml"]
    with pytest.raises(OSError):
        _write(tmp_path, {"policy.yaml": "include: [other.yaml]\n"})


@pytest.mark.parametrize(
    "main,files",
    [
        ("include: [../x.yaml]\n", {}),
        ("include: [sub/x.yaml]\n", {}),
        ("include: [{file: a.yaml, scope: x}]\n", {"a.yaml": "rules: []\n"}),
        ("include: [a.yaml, a.yaml]\n", {"a.yaml": "rules: []\n"}),
        ("include: [a.yaml]\n", {"a.yaml": "default_action: allow\nrules: []\n"}),
        ("include: [a.yaml]\n", {"a.yaml": "include: [b.yaml]\n"}),
        ("include: [a.yaml, b.yaml]\n", {"a.yaml": ALLOW_EXAMPLE % ("r", "allow"), "b.yaml": ALLOW_EXAMPLE % ("r", "allow")}),
        ("include: [{file: a.yaml, box: 'bad name'}]\n", {"a.yaml": "rules: []\n"}),
    ],
)
def test_include_invalid(tmp_path, main, files):
    with pytest.raises(pe.PolicyError):
        _write(tmp_path, {"policy.yaml": main, **files})


def test_first_match_wins_and_default_deny():
    p = policy(
        {"name": "no-delete", "match": {"methods": ["DELETE"]}, "action": "deny"},
        {"name": "all", "match": {"hosts": ["api.example.com"]}, "action": "allow"},
    )
    assert p.evaluate(req("GET")).action == "allow"
    d = p.evaluate(req("DELETE"))
    assert (d.action, d.rule) == ("deny", "no-delete")
    assert p.evaluate(req(host="other.com")).rule == "<default>"


@pytest.mark.parametrize(
    "pattern,host,ok",
    [
        ("*.example.com", "a.b.example.com", True),
        ("*.example.com", "example.com", False),
        ("*.example.com", "evil-example.com", False),
        ("api-*.example.com", "api-eu.example.com", True),
        ("api-*.example.com", "api-eu.x.example.com", False),
        ("Example.COM", "example.com.", True),
        ("~^(a|b)\\.example\\.com$", "b.example.com", True),
    ],
)
def test_host_patterns(pattern, host, ok):
    p = policy({"match": {"hosts": [pattern]}, "action": "allow"})
    assert p.evaluate(req(host=host)).allowed is ok


def test_ports_default_to_web_ports():
    p = policy({"match": {"hosts": ["h"]}, "action": "allow"})
    assert p.evaluate_connect("vm1", frozenset(), "h", 443).allowed
    assert not p.evaluate_connect("vm1", frozenset(), "h", 22).allowed
    p = policy({"match": {"hosts": ["h"], "ports": "*"}, "action": "allow"})
    assert p.evaluate_connect("vm1", frozenset(), "h", 22).allowed


def test_clients_and_groups():
    p = policy({"clients": ["vm1"], "groups": ["build"], "action": "allow"})
    assert p.evaluate(req(client="vm1")).allowed
    assert p.evaluate(req(client="vm2", groups=["build"])).allowed
    assert not p.evaluate(req(client="vm2", groups=["agents"])).allowed


@pytest.mark.parametrize(
    "path,ok",
    [
        ("/repos/acme/x/issues", True),
        ("/repos/acme/../evil/x", False),
        ("/repos/acme/%2e%2e/evil/x", False),
        ("/repos/acme%2F..%2Fevil/x", False),
        ("//repos//acme/x", True),
        ("/repos/acme", False),
    ],
)
def test_path_normalization(path, ok):
    p = policy({"match": {"paths": ["/repos/acme/**"]}, "action": "allow"})
    assert p.evaluate(req(url_path=path)).allowed is ok


def test_single_segment_glob():
    p = policy({"match": {"paths": ["/repos/acme/*/issues"]}, "action": "allow"})
    assert p.evaluate(req(url_path="/repos/acme/x/issues")).allowed
    assert not p.evaluate(req(url_path="/repos/acme/x/y/issues")).allowed


def test_query_conditions_and_strict():
    p = policy(
        {
            "match": {
                "query_strict": True,
                "query": {"q": {"regex": r".*\borg:acme\b.*"}, "per_page": {"lte": 100}, "sort": {"in": ["a", "b"], "optional": True}},
            },
            "action": "allow",
        }
    )
    assert p.evaluate(req(query=[("q", "foo org:acme"), ("per_page", "50")])).allowed
    assert not p.evaluate(req(query=[("q", "foo org:acme"), ("per_page", "500")])).allowed
    assert not p.evaluate(req(query=[("q", "foo org:acmex"), ("per_page", "5")])).allowed
    assert p.evaluate(req(query=[("q", "org:acme"), ("per_page", "5"), ("sort", "a")])).allowed
    assert not p.evaluate(req(query=[("q", "org:acme"), ("per_page", "5"), ("sort", "c")])).allowed
    assert not p.evaluate(req(query=[("q", "org:acme")])).allowed  # per_page is required
    assert not p.evaluate(req(query=[("q", "org:acme"), ("per_page", "5"), ("extra", "1")])).allowed
    # Repeated parameters: every value has to match (default match: all).
    assert not p.evaluate(req(query=[("q", "org:acme"), ("q", "org:evil"), ("per_page", "5")])).allowed


def test_json_conditions():
    p = policy(
        {
            "name": "deny-web",
            "match": {"json": {"tools[*].type": {"equals": "web_search", "match": "any"}}},
            "action": "deny",
        },
        {
            "name": "llm",
            "match": {
                "methods": ["POST"],
                "json": {
                    "model": ["m1", "m2"],
                    "max_tokens": {"type": "integer", "lte": 1000},
                    "messages[*].role": {"in": ["user", "system"]},
                    "stream": {"equals": False},
                    '["x.y"]': {"present": False},
                },
            },
            "action": "allow",
        },
    )

    def ev(body: str):
        return p.evaluate(req("POST", body=body.encode()))

    ok = '{"model":"m1","max_tokens":10,"stream":false,"messages":[{"role":"user"},{"role":"system"}]}'
    assert ev(ok).rule == "llm"
    assert ev(ok.replace('"m1"', '"m3"')).rule == "<default>"
    assert ev(ok.replace("10", "5000")).rule == "<default>"
    assert ev(ok.replace("10", '"10"')).rule == "<default>"  # string is not an integer
    assert ev(ok.replace("false", "0")).rule == "<default>"  # 0 is not false
    assert ev(ok.replace('"system"', '"developer"')).rule == "<default>"
    assert ev(ok[:-1] + ',"x.y":1}').rule == "<default>"
    assert ev(ok[:-1] + ',"tools":[{"type":"fn"},{"type":"web_search"}]}').rule == "deny-web"
    # Duplicate keys and non-JSON bodies never satisfy JSON conditions.
    assert ev(ok[:-1] + ',"model":"m9"}').rule == "<default>"
    assert ev("not json").rule == "<default>"
    assert p.evaluate(req("POST")).rule == "<default>"


def test_header_conditions_case_insensitive():
    p = policy({"match": {"headers": {"Content-Type": {"prefix": "application/json"}}}, "action": "allow"})
    assert p.evaluate(req(headers=[("content-type", "application/json; charset=utf-8")])).allowed
    assert not p.evaluate(req(headers=[("content-type", "text/plain")])).allowed


def test_connect_decisions():
    p = policy(
        {"name": "deny-host", "match": {"hosts": ["blocked.com"]}, "action": "deny"},
        {"name": "deny-post", "match": {"hosts": ["*.com"], "methods": ["POST"]}, "action": "deny"},
        {"name": "pass", "match": {"hosts": ["pinned.com"]}, "action": "passthrough"},
        {"name": "api", "match": {"hosts": ["api.com"], "methods": ["GET"]}, "action": "allow"},
    )
    g = frozenset()
    assert p.evaluate_connect("vm1", g, "blocked.com", 443).rule == "deny-host"
    assert p.evaluate_connect("vm1", g, "pinned.com", 443).action == "passthrough"
    assert p.evaluate_connect("vm1", g, "api.com", 443).rule == "api"
    assert p.evaluate_connect("vm1", g, "other.com", 443).action == "deny"


def test_upstream_tls_verify_flag_in_decision():
    p = policy(
        {"name": "dev", "match": {"hosts": ["192.168.1.5"], "ports": [4343]}, "upstream_tls_verify": False,
         "action": "allow"},
        {"name": "rest", "action": "allow"},
    )
    assert p.evaluate(req(host="192.168.1.5", port=4343)).upstream_tls_verify is False
    assert p.evaluate(req(host="192.168.1.5", port=443)).upstream_tls_verify is True
    assert p.evaluate(req(host="other.com")).upstream_tls_verify is True


@pytest.mark.parametrize(
    "rule,msg",
    [
        ({"action": "maybe"}, "action must be"),
        ({"match": {"hosts": ["x"], "methods": ["GET"]}, "action": "passthrough"}, "passthrough"),
        ({"match": {"host": ["x"]}, "action": "allow"}, "unknown match keys"),
        ({"match": {"query": {"a": {"regexp": "x"}}}, "action": "allow"}, "unknown operators"),
        ({"match": {"json": {"a..b": 1}}, "action": "allow"}, "invalid JSON path"),
        ({"match": {"paths": ["~(unclosed"]}, "action": "allow"}, "invalid regex"),
        ({"match": {"hosts": ["x"]}, "upstream_tls_verify": "no", "action": "allow"}, "true or false"),
        ({"match": {"hosts": ["x"]}, "upstream_tls_verify": False, "action": "passthrough"}, "only allowed with"),
        ({"match": {"hosts": ["x"]}, "upstream_tls_verify": False, "action": "deny"}, "only allowed with"),
        ({"match": {"methods": ["GET"]}, "upstream_tls_verify": False, "action": "allow"}, "exact host"),
        ({"match": {"hosts": ["*.lan"]}, "upstream_tls_verify": False, "action": "allow"}, "exact host"),
        ({"match": {"hosts": ["dev-?"]}, "upstream_tls_verify": False, "action": "allow"}, "exact host"),
        ({"match": {"hosts": ["~.*"]}, "upstream_tls_verify": False, "action": "allow"}, "exact host"),
    ],
)
def test_validation_errors(rule, msg):
    with pytest.raises(pe.PolicyError, match=msg):
        policy(rule)


def test_clients_tokens_and_source_networks():
    token = pe.generate_token()
    clients = pe.parse_clients(
        {"clients": {"vm1": {"token_hash": pe.hash_token(token), "groups": ["a"], "source_cidrs": ["10.0.0.0/24"]}}}
    )
    c = clients["vm1"]
    assert c.verify(token) and not c.verify(token + "x")
    assert c.source_allowed("10.0.0.7") and c.source_allowed("::ffff:10.0.0.7")
    assert not c.source_allowed("10.0.1.7")
    with pytest.raises(pe.PolicyError):
        pe.parse_clients({"clients": {"vm1": {"token_hash": "plaintext"}}})


def test_client_sort_order():
    sys.path.insert(0, str(ROOT / "proxy"))
    import policyctl

    names = ["b.copilot", "a.docker", "b.system", "a.pi", "a.claude", "a.vscode", "a.shell", "a.system", "b.shell"]
    assert sorted(names, key=policyctl.client_sort_key) == [
        "a.system", "a.shell", "a.vscode", "a.docker", "a.claude", "a.pi",
        "b.system", "b.shell", "b.copilot",
    ]


# --------------------------------------------------------------------------- box policies (boxes/<box>/policy.yaml)


def _boxes(tmp_path, boxes: dict[str, str], main: str = "include: [{boxes: ../boxes}]\n"):
    (tmp_path / "policy").mkdir()
    (tmp_path / "policy" / "policy.yaml").write_text(main)
    for name, content in boxes.items():
        (tmp_path / "boxes" / name).mkdir(parents=True)
        if content is not None:
            (tmp_path / "boxes" / name / "policy.yaml").write_text(content)
    return pe.load_policy(tmp_path / "policy" / "policy.yaml")


def test_box_policies_are_scoped_by_directory_name(tmp_path):
    # The rule of box1 names a client of box2: the directory decides, box2 never gets it.
    rule = "rules:\n  - {name: r1, clients: [box1.claude, box2.claude], match: {hosts: [api.example.com]}, action: allow}\n"
    p = _boxes(tmp_path, {"box1": rule, "box2": None})
    assert p.evaluate(req(client="box1.claude")).allowed
    assert not p.evaluate(req(client="box2.claude")).allowed
    assert [p.labels[f] for f in p.files] == ["box1/policy.yaml"]
    assert p.box_dirs == [tmp_path / "policy" / "../boxes"]


def test_box_policies_all_boxes_and_identities(tmp_path):
    p = _boxes(tmp_path, {"a": ALLOW_EXAMPLE % ("ra", "allow"), "b": ALLOW_EXAMPLE % ("rb", "allow")})
    assert sorted(p.labels.values()) == ["a/policy.yaml", "b/policy.yaml"]
    for client in ("a.system", "a.shell", "b.vscode"):
        assert p.evaluate(req(client=client)).allowed
    assert not p.evaluate(req(client="c.claude")).allowed


def test_box_policies_skip_invalid_names_and_missing_dir(tmp_path):
    p = _boxes(tmp_path, {"Bad_Name": ALLOW_EXAMPLE % ("r", "allow")})
    assert p.rules == [] and p.files == []
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "policy.yaml").write_text("include: [{boxes: ../nonexistent}]\n")
    assert pe.load_policy(tmp_path / "x" / "policy.yaml").rules == []


@pytest.mark.parametrize("main", [
    "include: [{boxes: /etc}]\n",
    "include: [{boxes: ../../etc}]\n",
    "include: [{boxes: ../boxes, box: x}]\n",
])
def test_box_policies_invalid_entry(tmp_path, main):
    with pytest.raises(pe.PolicyError):
        _boxes(tmp_path, {}, main)


def test_box_policy_may_only_contain_rules(tmp_path):
    with pytest.raises(pe.PolicyError, match="box1/policy.yaml"):
        _boxes(tmp_path, {"box1": "default_action: allow\n"})


# --------------------------------------------------------------------------- own rule files ({dir: <dir>})


def _site(tmp_path, files: dict[str, str], main: str = "include: [{dir: ../site}]\n"):
    (tmp_path / "policy").mkdir()
    (tmp_path / "policy" / "policy.yaml").write_text(main)
    (tmp_path / "site").mkdir()
    for name, content in files.items():
        (tmp_path / "site" / name).write_text(content)
    return pe.load_policy(tmp_path / "policy" / "policy.yaml")


def test_dir_include_all_yaml_files_sorted_unscoped(tmp_path):
    deny = "rules:\n  - {name: a-deny, match: {hosts: [api.example.com]}, action: deny}\n"
    p = _site(tmp_path, {
        "b.yaml": ALLOW_EXAMPLE % ("b-allow", "allow"),
        "a.yaml": deny,
        "_draft.yaml": ALLOW_EXAMPLE % ("draft", "allow"),
        "README.md": "not a rule file",
    })
    assert [p.labels[f] for f in p.files] == ["site/a.yaml", "site/b.yaml"]
    assert [r.name for r in p.rules] == ["a-deny", "b-allow"]
    # Unscoped: the rules apply to every identity, the first match (sorted by file name) decides.
    assert not p.evaluate(req(client="any.claude")).allowed
    assert p.rule_dirs == [tmp_path / "policy" / "../site"]


def test_dir_include_missing_dir_is_empty(tmp_path):
    (tmp_path / "policy").mkdir()
    (tmp_path / "policy" / "policy.yaml").write_text("include: [{dir: ../nonexistent}]\n")
    p = pe.load_policy(tmp_path / "policy" / "policy.yaml")
    assert p.rules == [] and p.files == []


@pytest.mark.parametrize("main", [
    "include: [{dir: /etc}]\n",
    "include: [{dir: ../../etc}]\n",
    "include: [{dir: ../site, groups: [g]}]\n",
])
def test_dir_include_invalid_entry(tmp_path, main):
    with pytest.raises(pe.PolicyError):
        _site(tmp_path, {}, main)


def test_dir_include_files_may_only_contain_rules(tmp_path):
    with pytest.raises(pe.PolicyError, match="site/x.yaml"):
        _site(tmp_path, {"x.yaml": "include: [y.yaml]\n"})
