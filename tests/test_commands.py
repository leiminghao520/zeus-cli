import hashlib
import json
from pathlib import Path
from stat import S_IMODE

import pytest

from zeus_cli.api import TICKETS
from zeus_cli.errors import NetworkError
from zeus_cli.main import main
from zeus_cli.transport import Response, User


class FakeTransport:
    def __init__(self, *, repo_responses=None, apps=(), app_details=None, pages=None, details=None,
                 post=None, legacy_projects=None, user=None):
        self.repo_responses = repo_responses or {}
        self.apps = list(apps)
        self.app_details = app_details or {}
        self.pages = pages or {}
        self.details = details or {}
        self.post = post if post is not None else Response(201, {"id": 123})
        self.legacy_projects = legacy_projects or {}
        self.user = user or User("demo", "测试账号", "tongdun")
        self.calls = []

    def current_user(self):
        return self.user

    def request(self, method, path, *, query, body=None, allow_write=False):
        self.calls.append((method, path, query, body, allow_write))
        if method == "POST":
            assert allow_write and path == TICKETS
            if isinstance(self.post, Exception):
                raise self.post
            return self.post
        assert method == "GET" and not allow_write
        if path == "/cmdb/TdApp/tdapp_detail/":
            return Response(200, self.apps)
        if path == "/cmdb/TdApp":
            return Response(200, {"results": self.app_details[query["name"]]})
        if path == "/ticket/git_repo/":
            return self.repo_responses.get(query["repo"], Response(200, {"principal": "负责人甲", "leader": ""}))
        if path == "/ticket/gitlab/projects":
            key = (query.get("group"), query.get("project"))
            repo = f"{query.get('group')}/{query.get('project')}"
            entry = self.legacy_projects.get(key, self.legacy_projects.get(repo))
            if isinstance(entry, Exception):
                raise entry
            if isinstance(entry, Response):
                return entry
            if entry is not None:
                return Response(200, entry)
            return Response(200, {"count": 0, "results": []})
        if path == TICKETS:
            return Response(200, self.pages.get(query["page"], {"results": [], "next": None}))
        if path.startswith(TICKETS):
            return Response(200, self.details[path.removeprefix(TICKETS)])
        pytest.fail(f"收到未预期的请求 {path}")


@pytest.fixture
def manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    path = tmp_path / "repos.yml"
    path.write_text(
        "reason: 客户项目维护\nitems:\n  - app/turing\n"
        "  - {repo: module/other, access: r, validity: threeMonth, maintainer: true}\n",
        encoding="utf-8",
    )
    return path


def apply(path, transport, *flags):
    return main(["gitlab", "apply", "--file", str(path), "--format", "json", *flags], transport=transport)


def preview_hash(path, transport, capsys, *flags):
    assert apply(path, transport, *flags) == 0
    return json.loads(capsys.readouterr().out)["plan_hash"]


def test_preview_is_read_only_and_hash_matches_final_payload(manifest, capsys):
    transport = FakeTransport(
        apps=[{"name": "turing", "repo": "turing", "entity": "xiaodun"}],
        repo_responses={"app/turing": Response(200, {"principal": "负责人甲", "leader": "", "project_level": "core"})},
    )
    plan_hash = preview_hash(manifest, transport, capsys)
    assert [method for method, *_ in transport.calls] == ["GET", "GET", "GET"]
    assert transport.calls[0][2] == {
        "format": "json", "only_app_info": "true", "need_detail_info": "false", "tenant": "all",
    }
    assert transport.calls[1][2] == {
        "repo": "app/turing", "application": "turing", "application_tenant": "xiaodun", "tenant": "tongdun",
    }
    assert transport.calls[2][2] == {"repo": "module/other", "tenant": "tongdun"}
    assert not (manifest.parent / ".zeus-cli").exists()

    assert apply(manifest, transport, "--submit", "--plan", plan_hash) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["ticket_id"] == 123
    assert [entry[0] for entry in transport.calls[-2:]] == ["GET", "POST"]
    method, path, query, payload, allow_write = transport.calls[-1]
    assert (method, path, query, allow_write) == ("POST", TICKETS, {"tenant": "tongdun"}, True)
    assert set(payload) == {"creator", "creator_name", "application", "type", "content"}
    assert payload["type"] == "Gitlab"
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
    ).hexdigest()
    assert plan_hash == digest[:12]

    content = json.loads(payload["content"])
    assert content["extraApprovers"] == ["负责人甲"]
    assert content["leaders"] == [""]
    assert content["isCore"] is True
    app, normal = content["auths"]
    assert app == {
        "git_type": "app", "application": "turing", "repo": "app/turing", "type": "rw",
        "maintainer": "no", "reason": "客户项目维护", "validity": "sixMonth", "application_tenant": "xiaodun",
        "project_level": "core", "owner": "负责人甲", "leader": "",
    }
    assert normal["git_type"] == "normal" and normal["application"] == ""
    assert normal["type"] == "r" and normal["maintainer"] == "yes" and normal["validity"] == "threeMonth"
    assert not {"application_tenant", "project_type", "project_level"} & normal.keys()
    history = Path(output["history"])
    assert S_IMODE(history.parent.stat().st_mode) == 0o700
    assert S_IMODE(history.stat().st_mode) == 0o600
    assert json.loads(history.read_text(encoding="utf-8"))["status"] == "submitted"


def test_changed_hash_blocks_before_ticket_lookup(manifest, capsys):
    original = FakeTransport()
    plan_hash = preview_hash(manifest, original, capsys)
    transport = FakeTransport(repo_responses={"app/turing": Response(200, {"principal": "新负责人"})})
    assert apply(manifest, transport, "--submit", "--plan", plan_hash) == 2
    assert "哈希" in capsys.readouterr().err
    assert all(method == "GET" and path != TICKETS for method, path, *_ in transport.calls)


def test_manifest_checks_all_and_requires_explicit_skip(manifest, capsys):
    with manifest.open("a", encoding="utf-8") as stream:
        stream.write("  - module/no-owner\n  - module/error\n")
    transport = FakeTransport(repo_responses={
        "app/turing": Response(404, {"code": "gitlab_repo_not_found"}),
        "module/no-owner": Response(500, {"detail": "无法查到仓库对应的负责人"}),
        "module/error": Response(502, invalid_json=True),
    })
    assert apply(manifest, transport) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["plan_hash"] is None
    assert result["summary"] == {"ok": 1, "not_found": 1, "no_owner": 1, "error": 1}
    assert [row["repo"] for row in result["items"]] == [
        "app/turing", "module/other", "module/no-owner", "module/error",
    ]
    assert apply(manifest, transport, "--skip-invalid") == 0
    result = json.loads(capsys.readouterr().out)
    assert [row["repo"] for row in result["items"] if row.get("skipped")] == [
        "app/turing", "module/no-owner", "module/error",
    ]
    assert apply(manifest, transport, "--skip-invalid", "--submit", "--plan", result["plan_hash"]) == 0
    assert [auth["repo"] for auth in json.loads(transport.calls[-1][3]["content"])["auths"]] == ["module/other"]


@pytest.mark.parametrize("post", [
    NetworkError("超时"), Response(201, invalid_json=True), Response(200, {"success": True}),
    Response(502, {"message": "网关错误"}),
])
def test_unknown_submission_never_retries(manifest, capsys, post):
    transport = FakeTransport(post=post)
    plan_hash = preview_hash(manifest, transport, capsys)
    assert apply(manifest, transport, "--submit", "--plan", plan_hash) == 5
    output = capsys.readouterr()
    assert "结果不明，先用 ticket list 核对，不要重复提交" in output.err
    assert sum(method == "POST" for method, *_ in transport.calls) == 1
    result = json.loads(output.out)
    assert result["mode"] == "submission_unknown"
    history = Path(result["history"])
    assert json.loads(history.read_text(encoding="utf-8"))["status"] == "unknown"


def test_duplicate_on_later_page_blocks_post(manifest, capsys):
    transport = FakeTransport(pages={
        1: {"next": "下一页", "results": [
            {"id": 1, "type": "Gitlab", "status": "SOLVED", "content": {"auths": [{"repo": "app/turing"}]}}
        ]},
        2: {"next": None, "results": [{"id": 2, "type": "Gitlab", "status": "PROCESSING"}]},
    }, details={
        "2": {"creator": "demo", "content": json.dumps({"auths": [{"repo": "module/other"}]})},
    })
    plan_hash = preview_hash(manifest, transport, capsys)
    assert apply(manifest, transport, "--submit", "--plan", plan_hash) == 2
    output = capsys.readouterr()
    assert json.loads(output.out)["duplicates"] == [{"id": 2, "status": "处理中", "repos": ["module/other"]}]
    assert "未结束" in output.err
    assert {path for _, path, *_ in transport.calls} >= {TICKETS, TICKETS + "2"}
    assert all(method == "GET" for method, *_ in transport.calls)


def test_application_address_exact_match_and_fallback(manifest, capsys):
    transport = FakeTransport(
        apps=[{"name": "turing"}, {"name": "other", "repo": "other", "repo_group": "module"}],
        app_details={"turing": [{"name": "turing-old", "repo": "old"}, {"name": "turing", "repo": "turing"}]},
    )
    assert main(["gitlab", "check", "--file", str(manifest)], transport=transport) == 0
    result = capsys.readouterr()
    assert "通过 2" in result.out
    assert [call[2] for call in transport.calls if call[1] == "/ticket/git_repo/"] == [
        {"repo": "app/turing", "application": "turing", "tenant": "tongdun"},
        {"repo": "module/other", "tenant": "tongdun"},
    ]


@pytest.mark.parametrize("content", [
    "reason: '  '\nitems: [app/turing]",
    "reason: 测试\nitems: [app/turing, {repo: app/turing}]",
    "reason: 测试\naccess: x\nitems: [app/turing]",
    "reason: 测试\nreason: 重复\nitems: [app/turing]",
    "reason: 测试\nitems: [{repo: app/turing, maintainer: 'false'}]",
])
def test_invalid_manifest_is_rejected_before_browser(manifest, capsys, content):
    manifest.write_text(content, encoding="utf-8")
    assert apply(manifest, None) == 2
    assert capsys.readouterr().err


def test_ticket_status_translation_and_owner_filter(capsys):
    ticket = {"id": 51, "type": "Gitlab", "status": "APPROVING", "creator": "demo", "token": "不应输出",
              "content": json.dumps({"auths": [{"repo": "app/turing", "token": "不应输出"}]})}
    transport = FakeTransport(
        pages={1: {"next": None, "results": [ticket]}},
        details={"51": ticket, "52": {"creator": "other"}},
    )
    assert main(["--format", "json", "ticket", "list", "--page-size", "3"], transport=transport) == 0
    assert transport.calls[-1][2] == {"username": "demo", "tenant": "tongdun", "page": 1, "page_size": 3}
    listed = capsys.readouterr().out
    assert json.loads(listed)["items"][0]["status_text"] == "审核中"
    assert "不应输出" not in listed
    assert main(["ticket", "show", "51", "--format", "json"], transport=transport) == 0
    detail = json.loads(capsys.readouterr().out)
    assert detail["auths"] == [{"repo": "app/turing"}]
    assert main(["ticket", "show", "52"], transport=transport) == 4


def test_app_reverse_lookup_when_name_differs_from_repo(tmp_path, capsys):
    path = tmp_path / "repos.yml"
    path.write_text("reason: 测试\nitems:\n  - app/demo-service-api\n", encoding="utf-8")
    transport = FakeTransport(apps=[{"name": "demo-service", "repo": "demo-service-api", "entity": "xiaodun"}])
    assert main(["gitlab", "check", "--file", str(path)], transport=transport) == 0
    out = capsys.readouterr().out
    assert "应用仓库" in out
    assert "demo-service" in out
    git_repo_calls = [call[2] for call in transport.calls if call[1] == "/ticket/git_repo/"]
    assert git_repo_calls == [
        {"repo": "app/demo-service-api", "application": "demo-service", "application_tenant": "xiaodun", "tenant": "tongdun"}
    ]


def test_app_reverse_lookup_conflict_and_explicit_application(tmp_path, capsys):
    path = tmp_path / "repos.yml"
    path.write_text("reason: 测试\nitems:\n  - app/shared-repo\n", encoding="utf-8")
    apps = [
        {"name": "app-b", "repo": "shared-repo", "entity": "xiaodun"},
        {"name": "app-a", "repo": "shared-repo", "entity": "xiaodun"},
    ]
    transport = FakeTransport(apps=apps)
    assert apply(path, transport) == 2
    result = json.loads(capsys.readouterr().out)
    row = result["items"][0]
    assert row["status"] == "error"
    assert "app-a" in row["message"] and "app-b" in row["message"]
    assert not any(call[1] == "/ticket/git_repo/" for call in transport.calls)

    path.write_text("reason: 测试\nitems:\n  - {repo: app/shared-repo, application: app-b}\n", encoding="utf-8")
    transport = FakeTransport(apps=apps)
    assert apply(path, transport) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["items"][0]["status"] == "ok"
    assert result["items"][0]["application"] == "app-b"


def test_explicit_git_type_normal_and_app(tmp_path, capsys):
    path = tmp_path / "repos.yml"
    path.write_text("reason: 测试\nitems:\n  - {repo: app/turing, git_type: normal}\n", encoding="utf-8")
    transport = FakeTransport(apps=[{"name": "turing", "repo": "turing", "entity": "xiaodun"}])
    assert main(["gitlab", "check", "--file", str(path)], transport=transport) == 0
    out = capsys.readouterr().out
    assert "其它仓库" in out
    assert not any(call[1] == "/cmdb/TdApp/tdapp_detail/" for call in transport.calls)
    assert [call[2] for call in transport.calls if call[1] == "/ticket/git_repo/"] == [
        {"repo": "app/turing", "tenant": "tongdun"}
    ]

    assert apply(path, transport) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["items"][0]["git_type"] == "normal"

    path.write_text("reason: 测试\nitems:\n  - {repo: module/missing, git_type: app}\n", encoding="utf-8")
    transport = FakeTransport(apps=[{"name": "turing", "repo": "turing", "entity": "xiaodun"}])
    assert apply(path, transport) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["items"][0]["status"] == "error"
    assert result["items"][0]["git_type"] == "app"
    assert not any(call[1] == "/ticket/git_repo/" for call in transport.calls)


@pytest.mark.parametrize("content", [
    "reason: 测试\nitems: [{repo: app/turing, git_type: invalid}]",
    "reason: 测试\nitems: [{repo: app/turing, git_type: normal, application: turing}]",
])
def test_invalid_git_type_manifest_rejected(tmp_path, capsys, content):
    path = tmp_path / "repos.yml"
    path.write_text(content, encoding="utf-8")
    assert apply(path, None) == 2
    assert capsys.readouterr().err


def test_no_owner_lookup_legacy_owner_and_degradation(tmp_path, capsys):
    path = tmp_path / "repos.yml"
    path.write_text(
        "reason: 测试\nitems:\n  - internal/demo-repo\n  - module/mismatch\n  - module/fail\n",
        encoding="utf-8",
    )
    transport = FakeTransport(
        repo_responses={
            "internal/demo-repo": Response(500, {"detail": "无法查到仓库对应的负责人"}),
            "module/mismatch": Response(500, {"detail": "无法查到仓库对应的负责人"}),
            "module/fail": Response(200, {"principal": ""}),
        },
        legacy_projects={
            ("internal", "demo-repo"): {"count": 1, "results": [
                {"group": "internal", "project": "demo-repo", "principal": '["legacy.owner"]'}
            ]},
            ("module", "mismatch"): {"count": 1, "results": [
                {"group": "other", "project": "mismatch", "principal": '["someone"]'}
            ]},
            ("module", "fail"): NetworkError("超时"),
        },
    )
    assert main(["gitlab", "check", "--file", str(path)], transport=transport) == 0
    out = capsys.readouterr().out
    assert "待补录负责人（可发给运维）" in out
    assert "legacy.owner" in out

    assert apply(path, transport) == 2
    result = json.loads(capsys.readouterr().out)
    rows = {row["repo"]: row for row in result["items"]}
    assert rows["internal/demo-repo"]["status"] == "no_owner"
    assert rows["internal/demo-repo"]["suggested_owner"] == "legacy.owner"
    assert rows["module/mismatch"]["status"] == "no_owner"
    assert rows["module/mismatch"]["suggested_owner"] is None
    assert rows["module/fail"]["status"] == "no_owner"
    assert rows["module/fail"]["suggested_owner"] is None

    # 当用户已在 xiaodun 租户时，不重复查 xiaodun 旧租户项目表。
    xiaodun_transport = FakeTransport(
        user=User("demo", "测试账号", "xiaodun"),
        repo_responses={"internal/demo-repo": Response(500, {"detail": "无法查到仓库对应的负责人"})},
    )
    path.write_text("reason: 测试\nitems:\n  - internal/demo-repo\n", encoding="utf-8")
    assert apply(path, xiaodun_transport) == 2
    capsys.readouterr()
    assert not any(call[1] == "/ticket/gitlab/projects" for call in xiaodun_transport.calls)
