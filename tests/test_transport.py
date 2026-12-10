import json
import subprocess

import pytest

from zeus_cli.errors import ConfigError, NetworkError, ResponseError
from zeus_cli.main import main
from zeus_cli.transport import BrowserTransport, ORIGIN, parse_eval_output


def completed(args, value, status=0):
    text = f"### Result\n{json.dumps(value, indent=2)}\n### Ran Playwright code\n脚本\n"
    return subprocess.CompletedProcess(args, status, text, "")


@pytest.mark.parametrize("output", [
    '\n### Result\r\n{"value": [1, 2]}\r\n### Ran Playwright code\r\n附加文本',
    '### Result\n{\n  "value": [1, 2]\n}\n',
    '{"value": [1, 2]}',
])
def test_parse_eval_output(output):
    assert parse_eval_output(output) == {"value": [1, 2]}


@pytest.mark.parametrize("output", [
    "### Result\n{}\n### Error\n不输出原始错误",
    "### Error: 页面不可用\n不输出原始错误",
    "### Result\n非 JSON 响应",
])
def test_parse_eval_errors(output):
    with pytest.raises(ResponseError):
        parse_eval_output(output)


@pytest.mark.parametrize("method,path,allowed", [
    ("POST", "/ticket/tickets/", False), ("PUT", "/ticket/tickets/", False),
    ("DELETE", "/ticket/tickets/", False), ("PATCH", "/ticket/tickets/", False),
    ("POST", "/other", True), ("PUT", "/ticket/tickets/", True),
])
def test_write_guard_before_any_subprocess(method, path, allowed):
    def fail(*args, **kwargs):
        pytest.fail("传输层必须在运行浏览器命令前拦截写请求")

    with pytest.raises(ConfigError):
        BrowserTransport(runner=fail).request(method, path, allow_write=allowed)


@pytest.mark.parametrize("failure", [
    None, {"kind": "origin"}, {"kind": "identity"}, {"kind": "login"},
    {"kind": "response", "status": 401}, {"kind": "response", "status": 403},
    {"kind": "response", "status": 302},
])
def test_auth_failure_exits_3(failure, capsys):
    responses = iter([
        {"kind": "user", "user": {"username": "demo", "realname": "", "tenantId": "tongdun"}},
        failure,
    ])
    def runner(args, **kwargs):
        if args[0] == "agent-login":
            return subprocess.CompletedProcess(args, 0, "live\n" if failure else "", "")
        return completed(args, next(responses))

    assert main(["auth", "status", "--format", "json"], transport=BrowserTransport(runner=runner)) == 3
    out = capsys.readouterr()
    assert json.loads(out.out) == {"authenticated": False}
    assert "agent-login https://zeus.tongdun.cn" in out.err


def test_auth_status_and_json_encoded_eval(tmp_path, capsys):
    calls = []
    user = {"username": '例");throw new Error("x', "realname": "测试账号", "tenantId": "tongdun"}
    def runner(args, **kwargs):
        assert kwargs["cwd"] == tmp_path
        assert isinstance(args, list) and not kwargs.get("shell")
        calls.append(args)
        if args[0] == "agent-login":
            assert args == ["agent-login", "--live", ORIGIN]
            return subprocess.CompletedProcess(args, 0, "zeus-live\n", "")
        assert args[:3] == ["playwright-cli", "-s=zeus-live", "eval"]
        params, _ = json.JSONDecoder().raw_decode(args[3].split("const params = ", 1)[1])
        assert params["origin"] == ORIGIN and params["userKey"] == "zeusUser"
        assert params["timeout"] > 0 and 'redirect: "manual"' in args[3]
        assert args[3].index("location.origin") < args[3].index("fetch(")
        if "path" in params:
            assert params["method"] == "GET" and params["path"] == "/ticket/tickets/"
            assert params["query"] == {"username": user["username"], "page": 1, "page_size": 1, "tenant": "tongdun"}
            return completed(args, {"kind": "response", "status": 200, "body": {"results": [], "next": None}})
        return completed(args, {"kind": "user", "user": {**user, "token": "不应输出"}})

    transport = BrowserTransport(runner=runner, home=tmp_path)
    assert main(["auth", "--format", "json", "status"], transport=transport) == 0
    assert json.loads(capsys.readouterr().out) == {"authenticated": True, **user}
    assert len(calls) == 3


@pytest.mark.parametrize("method,attempts", [("GET", 2), ("POST", 1)])
def test_network_retry_only_for_get(method, attempts):
    evaluations = []
    def runner(args, **kwargs):
        if args[0] == "agent-login":
            return subprocess.CompletedProcess(args, 0, "zeus-live\n", "")
        evaluations.append(args)
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    transport = BrowserTransport(runner=runner)
    with pytest.raises(NetworkError):
        transport.request(method, "/ticket/tickets/", allow_write=method == "POST")
    assert len(evaluations) == attempts
