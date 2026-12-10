from __future__ import annotations

import json
import re

from zeus_cli.errors import CliError, ConfigError, NotFoundError, ResponseError, UnknownSubmission

TICKETS = "/ticket/tickets/"
STATUSES = {
    "WAITING": "等待中", "APPROVING": "审核中", "PROCESSING": "处理中",
    "SOLVED": "已处理", "FAILED": "拒处理", "PROCESS_FAILED": "执行失败",
    "ROLLBACK": "已回退", "RETRIEVE": "已取回", "CLOSED": "已关闭",
}
ACTIVE_STATUSES = {"WAITING", "APPROVING", "PROCESSING"}


def valid_ticket_id(value):
    if type(value) is int:
        return value > 0
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_-]+", value))


def get_json(response):
    if response.status == 404:
        raise NotFoundError("对象不存在或当前账号没有访问权限")
    if not 200 <= response.status < 300:
        raise CliError(f"Zeus 接口返回 HTTP {response.status}")
    if response.invalid_json:
        raise ResponseError("Zeus 接口未返回有效 JSON")
    return response.body


def _scalar(value):
    return value if isinstance(value, str) or type(value) is int else None


def ticket_status(ticket):
    value = ticket.get("status", ticket.get("state"))
    return value if isinstance(value, str) else ""


def ticket_content(ticket):
    content = ticket.get("content")
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except ValueError:
            return None
    return content if isinstance(content, dict) else None


def ticket_auths(ticket):
    content = ticket_content(ticket)
    auths = content.get("auths") if content else None
    return auths if isinstance(auths, list) else None


def ticket_view(ticket, *, detail=False):
    status = ticket_status(ticket)
    result = {
        "id": _scalar(ticket.get("id")),
        "type": _scalar(ticket.get("type")),
        "status": status or None,
        "status_text": STATUSES.get(status, "未知状态"),
        "creator": _scalar(ticket.get("creator")),
        "creator_name": _scalar(ticket.get("creator_name")),
    }
    auths = ticket_auths(ticket)
    if auths is not None:
        keys = ("repo", "application", "type", "maintainer", "validity", "owner", "leader", "reason",
                "git_type", "application_tenant", "project_type", "project_level")
        result["repos"] = [_scalar(auth.get("repo")) for auth in auths if isinstance(auth, dict) and auth.get("repo")]
        if detail:
            result["auths"] = [
                {key: _scalar(auth[key]) for key in keys if key in auth}
                for auth in auths if isinstance(auth, dict)
            ]
    return result


class ZeusAPI:
    def __init__(self, transport):
        self.transport = transport
        self.user = transport.current_user()

    def get(self, path, *, tenant=None, **query):
        query["tenant"] = self.user.tenantId if tenant is None else tenant
        return self.transport.request("GET", path, query=query)

    def ticket_page(self, page=1, page_size=10):
        body = get_json(self.get(TICKETS, username=self.user.username, page=page, page_size=page_size))
        if not isinstance(body, dict) or not isinstance(body.get("results"), list):
            raise ResponseError("无法识别工单列表")
        if any(not isinstance(row, dict) for row in body["results"]):
            raise ResponseError("工单列表包含无法识别的条目")
        if "next" not in body and type(body.get("count")) is not int:
            raise ResponseError("工单列表缺少分页信息")
        return body

    def my_tickets(self, page_size=10):
        page = 1
        seen = set()
        while True:
            body = self.ticket_page(page, page_size)
            rows = body["results"]
            yield from (row for row in rows if not isinstance(row.get("creator"), str)
                        or row["creator"] == self.user.username)
            more = bool(body["next"]) if "next" in body else page * page_size < body["count"]
            if not more:
                return
            ids = tuple(_scalar(row.get("id")) for row in rows)
            if not rows or ids in seen:
                raise ResponseError("工单列表分页异常，无法继续读取")
            seen.add(ids)
            page += 1

    def my_ticket(self, ticket_id):
        if not valid_ticket_id(ticket_id):
            raise ConfigError("工单 ID 格式无效")
        body = get_json(self.get(f"{TICKETS}{ticket_id}"))
        if not isinstance(body, dict) or not isinstance(body.get("creator"), str):
            raise ResponseError("无法识别工单详情或创建人")
        if body["creator"] != self.user.username:
            raise NotFoundError("该工单不在我提交的工单中")
        return body

    def duplicate_tickets(self, repos):
        duplicates = []
        for row in self.my_tickets():
            if row.get("type") != "Gitlab" or ticket_status(row) not in ACTIVE_STATUSES:
                continue
            auths = ticket_auths(row)
            if auths is None and valid_ticket_id(row.get("id")):
                try:
                    detail = self.my_ticket(row["id"])
                except NotFoundError:
                    continue
                auths = ticket_auths(detail)
            overlap = sorted({
                auth["repo"] for auth in auths or []
                if isinstance(auth, dict) and isinstance(auth.get("repo"), str) and auth["repo"] in repos
            })
            if overlap:
                duplicates.append({
                    "id": _scalar(row.get("id")), "status": STATUSES[ticket_status(row)], "repos": overlap,
                })
        return duplicates

    def submit(self, payload):
        response = self.transport.request(
            "POST", TICKETS, query={"tenant": self.user.tenantId}, body=payload, allow_write=True,
        )
        if response.invalid_json or not isinstance(response.body, dict):
            raise UnknownSubmission()
        if 400 <= response.status < 500 and response.status != 408:
            raise CliError(f"Zeus 拒绝了提交（HTTP {response.status}）")
        ticket_id = response.body.get("id")
        if (200 <= response.status < 300 and valid_ticket_id(ticket_id)
                and response.body.get("success") is not False):
            return ticket_id
        raise UnknownSubmission()
