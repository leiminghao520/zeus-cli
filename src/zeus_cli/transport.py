from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zeus_cli.errors import AuthError, CliError, ConfigError, NetworkError, ResponseError

ORIGIN = "https://zeus.tongdun.cn"
FETCH_TIMEOUT_MS = 15000
PROFILE_NAME = "zeus.tongdun.cn"
SESSION_NAME = f"login-{PROFILE_NAME}"

EVAL_SCRIPT = r"""
    if (location.origin !== params.origin) return {kind: "origin"};
    let user;
    try {
        const value = JSON.parse(localStorage.getItem(params.userKey));
        const {username, realname, tenantId} = value;
        if (![username, realname, tenantId].every(v => typeof v === "string")
            || !username.trim() || !tenantId.trim()) return {kind: "identity"};
        user = {username, realname, tenantId};
    } catch {
        return {kind: "identity"};
    }
    if (!params.path) return {kind: "user", user};
    if (params.user && Object.keys(user).some(key => user[key] !== params.user[key])) {
        return {kind: "identity_changed"};
    }
    const url = new URL(params.path, params.origin);
    if (url.origin !== params.origin) return {kind: "origin"};
    url.search = new URLSearchParams(params.query);
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), params.timeout);
    const options = {
        method: params.method,
        credentials: "same-origin",
        redirect: "manual",
        signal: controller.signal,
        headers: {Accept: "application/json"},
    };
    if (params.body !== null) {
        options.headers["Content-Type"] = "application/json";
        options.body = JSON.stringify(params.body);
    }
    try {
        const response = await fetch(url, options);
        const status = response.status;
        if (response.type === "opaqueredirect" || (status >= 300 && status < 400)
            || status === 401 || status === 403) return {kind: "login"};
        const contentType = response.headers.get("content-type") || "";
        const raw = await response.text();
        // Zeus 部分接口返回 JSON 却标成 text/html，须先按 JSON 解析再判断登录页。
        try {
            return {kind: "response", status, body: JSON.parse(raw)};
        } catch {}
        const html = /(?:text\/html|application\/xhtml\+xml)/i.test(contentType)
            || /^\s*(?:<!doctype\s+html|<html[\s>]|<head[\s>]|<body[\s>]|<form[\s>])/i.test(raw);
        if (html && (response.ok || /登录|log\s*in|sign\s*in|type\s*=\s*["']password/i.test(raw))) {
            return {kind: "login"};
        }
        return {kind: "response", status, invalid_json: true};
    } catch {
        return {kind: "network"};
    } finally {
        clearTimeout(timeout);
    }
"""


@dataclass(frozen=True)
class User:
    username: str
    realname: str
    tenantId: str


@dataclass(frozen=True)
class Response:
    status: int
    body: Any = None
    invalid_json: bool = False


def parse_eval_output(stdout: str) -> Any:
    markers = list(re.finditer(r"^[ \t]*### ([^\r\n]+?)\s*$", stdout, re.MULTILINE))
    if any(marker[1].startswith("Error") for marker in markers):
        raise ResponseError("Playwright 执行页面脚本失败")
    for index, marker in enumerate(markers):
        if marker[1] == "Result":
            end = markers[index + 1].start() if index + 1 < len(markers) else len(stdout)
            stdout = stdout[marker.end():end]
            break
    try:
        return json.loads(stdout)
    except ValueError:
        raise ResponseError("无法解析 Playwright 返回的 JSON") from None


class BrowserTransport:
    def __init__(self, runner=None, home=None):
        self.runner = subprocess.run if runner is None else runner
        self.home = Path.home() if home is None else home
        self.session = None
        self.user = None

    @property
    def profile(self):
        return self.home / ".playwright-cli-profiles" / PROFILE_NAME

    def live_session(self):
        """返回正在使用 Zeus 登录目录的浏览器会话名，没有则返回 None。"""
        result = self._run(["playwright-cli", "list", "--all"], timeout=15)
        if result.returncode:
            raise CliError("无法读取 playwright-cli 的浏览器列表")
        name = None
        for line in result.stdout.splitlines():
            if not line.startswith(" "):
                match = re.match(r'- browser "(.+)":', line)
                name = match[1] if match else None
            elif name and line.strip() == f"- data-dir: {self.profile}":
                return name
        return None

    def open_login(self):
        """打开登录窗口；窗口已开着时返回 False。"""
        if self.live_session():
            return False
        self.profile.mkdir(mode=0o700, parents=True, exist_ok=True)
        # 浏览器进程会继承输出管道，收集输出会一直等到关窗，所以丢弃输出。
        result = self._run(
            ["playwright-cli", f"-s={SESSION_NAME}", "open", ORIGIN, "--browser", "chrome",
             "--headed", "--profile", str(self.profile)],
            timeout=60, capture=False,
        )
        if result.returncode:
            raise CliError("无法打开登录窗口，请确认已安装 Google Chrome")
        return True

    def _run(self, command, timeout, capture=True):
        pipe = subprocess.PIPE if capture else subprocess.DEVNULL
        try:
            return self.runner(
                command, cwd=self.home, stdout=pipe, stderr=pipe, stdin=subprocess.DEVNULL,
                encoding="utf-8", errors="replace", timeout=timeout, check=False,
            )
        except subprocess.TimeoutExpired:
            raise NetworkError("浏览器命令超时") from None
        except OSError:
            raise CliError(f"无法运行 {command[0]}，请检查工具是否已安装") from None

    def _eval(self, **params):
        if self.session is None:
            session = self.live_session()
            if not session:
                raise AuthError("没有打开的 Zeus 登录窗口")
            if not re.fullmatch(r"[\w.-]+", session, re.ASCII):
                raise AuthError("无法确认 Zeus 浏览器会话")
            self.session = session

        params.update(origin=ORIGIN, userKey="zeusUser", timeout=FETCH_TIMEOUT_MS)
        script = "async () => { const params = " + json.dumps(params, ensure_ascii=True) + ";"
        script += EVAL_SCRIPT + "}"
        result = self._run(
            ["playwright-cli", f"-s={self.session}", "eval", script],
            timeout=FETCH_TIMEOUT_MS / 1000 + 10,
        )
        if result.returncode and "### Error" not in result.stdout:
            raise ResponseError("Playwright 未能返回页面结果")
        value = parse_eval_output(result.stdout)
        if not isinstance(value, dict):
            raise ResponseError("Playwright 返回了异常的页面结果")
        kind = value.get("kind")
        if kind == "origin":
            raise AuthError("当前浏览器页面的来源不是 Zeus")
        if kind in ("identity", "identity_changed", "login"):
            raise AuthError("Zeus 登录失效或会话身份已变化")
        if kind == "network":
            raise NetworkError("Zeus 请求超时或网络连接失败")
        return value

    def current_user(self) -> User:
        if self.user is None:
            value = self._eval()
            user = value.get("user")
            if value.get("kind") != "user" or not isinstance(user, dict):
                raise ResponseError("无法识别 Zeus 用户信息")
            fields = [user.get(key) for key in ("username", "realname", "tenantId")]
            if not all(isinstance(field, str) for field in fields) or not fields[0].strip() or not fields[2].strip():
                raise AuthError("Zeus 会话缺少用户或租户信息")
            self.user = User(*fields)
        return self.user

    def request(self, method, path, *, query=None, body=None, allow_write=False) -> Response:
        method = method.upper()
        if method != "GET" and not (allow_write and method == "POST" and path == "/ticket/tickets/"):
            raise ConfigError("传输层拦截了未授权的写请求")
        if not re.fullmatch(r"/[A-Za-z0-9_./-]+", path) or path.startswith("//"):
            raise ConfigError("请求路径无效")
        attempts = 2 if method == "GET" else 1
        for attempt in range(attempts):
            try:
                value = self._eval(
                    method=method, path=path, query=query or {}, body=body,
                    user=vars(self.user) if self.user else None,
                )
                break
            except NetworkError:
                if attempt == attempts - 1:
                    raise
        status = value.get("status")
        if value.get("kind") != "response" or type(status) is not int or not 100 <= status <= 599:
            raise ResponseError("无法识别 Zeus 的 HTTP 响应")
        if status in (401, 403) or 300 <= status < 400:
            raise AuthError("Zeus 登录失效")
        return Response(status, value.get("body"), value.get("invalid_json") is True)
