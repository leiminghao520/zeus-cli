from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from zeus_cli.api import get_json
from zeus_cli.errors import AuthError, CliError, ConfigError, NetworkError, ResponseError, UnknownSubmission

CHECK_LABELS = {"ok": "通过", "not_found": "未迁移或不存在", "no_owner": "缺少负责人", "error": "校验错误"}
GIT_TYPE_LABELS = {"app": "应用仓库", "normal": "其它仓库"}
_MISSING = object()


def _optional_string(value):
    return value if isinstance(value, str) and value.strip() else None


class Applications:
    def __init__(self, api):
        self.api = api
        self.apps = None
        self.load_error = None
        self.details = {}

    def _load(self):
        body = get_json(self.api.get(
            "/cmdb/TdApp/tdapp_detail/", tenant="all", format="json",
            only_app_info="true", need_detail_info="false",
        ))
        if not isinstance(body, list) or any(not isinstance(app, dict) for app in body):
            raise ResponseError("无法识别 Zeus 应用列表")
        self.apps = [app for app in body if app.get("plevel") != "disabled"]

    def _detail(self, name):
        if name not in self.details:
            data = get_json(self.api.get("/cmdb/TdApp", tenant="all", name=name))
            if not isinstance(data, dict) or not isinstance(data.get("results"), list):
                raise ResponseError("无法识别 Zeus 应用补查结果")
            self.details[name] = next(
                (row for row in data["results"] if isinstance(row, dict) and row.get("name") == name), {},
            )
        return self.details[name]

    def _resolve_app(self, app, *, allow_detail):
        project = _optional_string(app.get("repo"))
        group = "app" if self.api.user.tenantId == "tongdun" else _optional_string(app.get("repo_group"))
        detail = {}
        if allow_detail and not (group and project):
            detail = self._detail(app["name"])
            project = project or _optional_string(detail.get("repo"))
            group = group or _optional_string(detail.get("repo_group"))
        tenant = next(
            (value for source in (app, detail) for key in ("owner__tenant", "entity")
             if (value := _optional_string(source.get(key)))),
            None,
        )
        # 补查后仍有仓库名但缺少组名时，按前端逻辑用所属租户兜底。
        if allow_detail and project and not group:
            group = "tongdun" if tenant == "tongdun" else "app"
        return (f"{group}/{project}" if group and project else None), tenant

    def match(self, item):
        if item.git_type == "normal":
            return "", None
        if self.apps is None:
            if self.load_error is not None:
                raise self.load_error
            try:
                self._load()
            except CliError as exc:
                self.load_error = exc
                raise
        if item.application:
            for app in self.apps:
                if app.get("name") != item.application:
                    continue
                resolved_repo, tenant = self._resolve_app(app, allow_detail=True)
                if resolved_repo == item.repo:
                    return app["name"], tenant
            raise ConfigError("指定的应用与清单中的仓库地址不匹配")

        project_name = item.repo.rsplit("/", 1)[-1]
        for app in self.apps:
            if app.get("name") != project_name:
                continue
            resolved_repo, tenant = self._resolve_app(app, allow_detail=True)
            if resolved_repo == item.repo:
                return app["name"], tenant

        # 第一轮按应用名未命中时，按仓库名回退反查，避免 name != repo 的应用被误判为其它仓库。
        matches = {}
        for app in self.apps:
            app_name = _optional_string(app.get("name"))
            if not app_name or app_name == project_name or _optional_string(app.get("repo")) != project_name:
                continue
            resolved_repo, tenant = self._resolve_app(app, allow_detail=False)
            if resolved_repo == item.repo and app_name not in matches:
                matches[app_name] = tenant
        if len(matches) == 1:
            return next(iter(matches.items()))
        if len(matches) > 1:
            names = ", ".join(sorted(matches))
            raise ConfigError(f"仓库对应多个应用（{names}），请在清单中用 application 指定")
        if item.git_type == "app":
            raise ConfigError("未在 Zeus 应用列表中找到匹配该仓库的应用")
        return "", None


def _parse_principals(value):
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.startswith("["):
            try:
                value = json.loads(text)
            except ValueError:
                return None
        else:
            return text
    if not isinstance(value, list):
        return None
    names = list(dict.fromkeys(
        item.strip() for item in value if isinstance(item, str) and item.strip()
    ))
    return ", ".join(names) if names else None


def _lookup_legacy_owner(api, repo):
    # 当前不在 xiaodun 租户时，只读反查旧租户仓库管理表中的原负责人作为补录参考。
    if api.user.tenantId == "xiaodun" or repo.count("/") != 1:
        return None
    group, project = repo.split("/", 1)
    try:
        response = api.get("/ticket/gitlab/projects", tenant="xiaodun", group=group, project=project)
    except AuthError:
        raise
    except CliError:
        return None
    if response.status != 200 or response.invalid_json or not isinstance(response.body, dict):
        return None
    results = response.body.get("results")
    if not isinstance(results, list):
        return None
    for entry in results:
        if isinstance(entry, dict) and entry.get("group") == group and entry.get("project") == project:
            return _parse_principals(entry.get("principal"))
    return None


def _no_owner_row(api, row, repo):
    suggested = _lookup_legacy_owner(api, repo)
    if suggested:
        row["suggested_owner"] = suggested
        message = f"请先联系运维设置仓库负责人（旧租户 xiaodun 原负责人：{suggested}）"
    else:
        message = "请先联系运维设置仓库负责人"
    return dict(row, status="no_owner", message=message), None


def _check_item(api, applications, item, reason):
    row = {
        "git_type": item.git_type or ("app" if item.application else "normal"),
        "repo": item.repo, "application": item.application or "", "access": item.access,
        "validity": item.validity, "maintainer": item.maintainer, "owner": None, "suggested_owner": None,
    }
    try:
        name, tenant = applications.match(item)
        row["application"] = name
        row["git_type"] = "app" if name else "normal"
        query = {"repo": item.repo}
        if name:
            query["application"] = name
            if tenant:
                query["application_tenant"] = tenant
        response = api.get("/ticket/git_repo/", **query)
    except AuthError:
        raise
    except CliError as exc:
        return dict(row, status="error", message=str(exc)), None

    data = response.body if isinstance(response.body, dict) else {}
    if response.status == 404 and data.get("code") == "gitlab_repo_not_found":
        return dict(row, status="not_found", message="仓库未迁移或不存在"), None
    if response.status == 500:
        message = " ".join(value for key in ("message", "msg", "detail", "error", "error_message", "error_msg")
                           if isinstance(value := data.get(key), str))
        if "负责人" in message or data.get("code") == "gitlab_repo_no_owner":
            return _no_owner_row(api, row, item.repo)
    if response.status != 200 or response.invalid_json or not isinstance(response.body, dict):
        return dict(row, status="error", message=f"无法校验仓库（HTTP {response.status}）"), None

    owner = _optional_string(data.get("principal"))
    if not owner:
        return _no_owner_row(api, row, item.repo)
    auth = {
        "git_type": "app" if name else "normal", "application": name, "repo": item.repo,
        "type": item.access, "maintainer": "yes" if item.maintainer else "no",
        "validity": item.validity, "reason": reason, "owner": owner,
    }
    if tenant:
        auth["application_tenant"] = tenant
    for key in ("leader", "project_type", "project_level"):
        if key in data:
            if data[key] is not None and not isinstance(data[key], str):
                return dict(row, status="error", message="仓库校验返回的审批信息格式异常"), None
            auth[key] = data[key]
    return dict(row, status="ok", owner=owner, message="通过"), auth


def _canonical(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def validate_manifest(api, manifest):
    applications = Applications(api)
    results = [_check_item(api, applications, item, manifest.reason) for item in manifest.items]
    rows = [row for row, _ in results]
    auths = [auth for _, auth in results if auth is not None]
    summary = {status: sum(row["status"] == status for row in rows) for status in CHECK_LABELS}
    return {"items": rows, "summary": summary}, auths


def make_payload(api, auths):
    leaders = dict.fromkeys(auth.get("leader", _MISSING) for auth in auths)
    content = {
        "auths": auths,
        "extraApprovers": list(dict.fromkeys(auth["owner"] for auth in auths)),
        # 前端对缺失的 leader 收集 undefined，序列化到数组时变为 null。
        "leaders": [None if leader is _MISSING else leader for leader in leaders],
        "isCore": any(auth.get("project_level") == "core" for auth in auths),
    }
    return {
        "creator": api.user.username, "creator_name": api.user.realname,
        "application": "", "type": "Gitlab", "content": _canonical(content),
    }


@contextmanager
def _history_lock():
    directory = Path.home() / ".zeus-cli" / "history"
    try:
        directory.parent.mkdir(mode=0o700, exist_ok=True)
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.parent.is_symlink() or directory.is_symlink():
            raise OSError()
        directory.chmod(0o700)
        fd = os.open(directory / ".lock", os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, "w") as lock:
            if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                raise OSError()
            os.fchmod(lock.fileno(), 0o600)
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield directory
    except OSError:
        raise CliError("提交记录目录不可写，或已有提交正在进行") from None


def _write_history(path, record):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(record, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(pending, path)
        finally:
            if pending.exists():
                pending.unlink()


def _submit(api, payload, plan_hash, auths, result):
    repos = {auth["repo"] for auth in auths}
    with _history_lock() as directory:
        duplicates = api.duplicate_tickets(repos)
        if duplicates:
            result["duplicates"] = duplicates
            return "存在未结束且包含相同仓库的 Gitlab 工单", 2

        time = datetime.now(timezone.utc)
        path = directory / f"{time:%Y%m%dT%H%M%S}-{uuid4().hex}.json"
        record = {
            "time": time.isoformat(), "username": api.user.username, "tenantId": api.user.tenantId,
            "plan_hash": plan_hash, "repos": sorted(repos), "status": "pending",
        }
        _write_history(path, record)
        result["history"] = str(path)
        try:
            ticket_id = api.submit(payload)
        except (NetworkError, ResponseError, UnknownSubmission, KeyboardInterrupt):
            record["status"] = "unknown"
            result["mode"] = "submission_unknown"
            error = UnknownSubmission()
        except CliError as exc:
            record["status"] = "rejected"
            result["mode"] = "submission_rejected"
            error = exc
        else:
            record.update(status="submitted", ticket_id=ticket_id)
            result.update(mode="submitted", ticket_id=ticket_id)
            error = None
        try:
            _write_history(path, record)
        except OSError:
            result["history_warning"] = "提交结果未能回写到本地记录，请以工单列表为准"
        return (str(error), error.exit_code) if error else (None, 0)


def apply_manifest(api, manifest, *, skip_invalid, submit, expected_hash):
    result, auths = validate_manifest(api, manifest)
    invalid = [row for row in result["items"] if row["status"] != "ok"]
    for row in invalid:
        row["skipped"] = skip_invalid
    result.update(mode="preview", reason=manifest.reason, plan_hash=None)
    if invalid and not skip_invalid:
        return result, "清单有未通过校验的条目，请修正后重新预览", 2
    if not auths:
        return result, "没有通过校验的条目可申请", 2

    payload = make_payload(api, auths)
    plan_hash = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()[:12]
    result["plan_hash"] = plan_hash
    if not submit:
        return result, None, 0
    if expected_hash != plan_hash:
        return result, "计划哈希与当前请求不一致，请重新预览并核对", 2
    error, code = _submit(api, payload, plan_hash, auths, result)
    return result, error, code
