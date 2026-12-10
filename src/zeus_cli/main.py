from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from zeus_cli.api import ZeusAPI, ticket_view, valid_ticket_id
from zeus_cli.apply import CHECK_LABELS, GIT_TYPE_LABELS, apply_manifest, validate_manifest
from zeus_cli.config import load_manifest
from zeus_cli.errors import AuthError, CliError, ConfigError
from zeus_cli.scan import scan_repos
from zeus_cli.transport import BrowserTransport

SCAN_LABELS = {"ok": "可访问", "inaccessible": "访问不到", "network_error": "网络或探测错误"}


class ArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, add_help=True, **kwargs):
        super().__init__(*args, add_help=False, **kwargs)
        self._positionals.title = "位置参数"
        self._optionals.title = "选项"
        if add_help:
            self.add_argument("-h", "--help", action="help", help="显示帮助并退出")

    def format_help(self):
        return super().format_help().replace("usage: ", "用法：", 1)

    def format_usage(self):
        return super().format_usage().replace("usage: ", "用法：", 1)

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}：参数有误，请使用 --help 查看用法。\n")


def build_parser():
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument("--format", choices=("text", "json"), default=argparse.SUPPRESS, help="输出格式，默认 text")
    parser = ArgumentParser(
        prog="zeus-cli", parents=[options], description="查询 Zeus 工单并申请 GitLab 仓库权限。",
        epilog="退出码：0 成功，2 参数或计划错误，3 登录失效，4 对象不可访问，5 操作失败或提交结果不明，6 响应异常，130 用户中断。",
    )
    commands = parser.add_subparsers(dest="command", title="命令")
    auth = commands.add_parser("auth", parents=[options], help="验证 Zeus 登录")
    actions = auth.add_subparsers(dest="action", title="子命令", required=True)
    actions.add_parser("login", parents=[options], help="打开浏览器窗口登录 Zeus")
    actions.add_parser("status", parents=[options], help="验证登录并显示当前用户和租户")

    gitlab = commands.add_parser("gitlab", parents=[options], help="扫描、校验或申请 GitLab 仓库权限")
    actions = gitlab.add_subparsers(dest="action", title="子命令", required=True)
    scan = actions.add_parser("scan", parents=[options], help="扫描目录中的 GitLab 仓库并探测访问权限")
    scan.add_argument("directory", metavar="目录", type=Path, help="起始目录，最多向下扫描四层")
    scan.add_argument("--out", metavar="清单", type=Path, help="把访问不到的仓库写入新清单")
    check = actions.add_parser("check", parents=[options], help="串行校验仓库及负责人")
    apply = actions.add_parser("apply", parents=[options], help="预览或提交权限申请")
    for action in (check, apply):
        action.add_argument("--file", metavar="清单", type=Path, required=True, help="仓库清单 YAML 文件")
    apply.add_argument("--skip-invalid", action="store_true", help="跳过校验未通过的条目并列出")
    apply.add_argument("--submit", action="store_true", help="提交工单，必须同时传入 --plan")
    apply.add_argument("--plan", metavar="哈希", help="预览显示的 12 位计划哈希")

    ticket = commands.add_parser("ticket", parents=[options], help="查看我提交的工单")
    actions = ticket.add_subparsers(dest="action", title="子命令", required=True)
    listing = actions.add_parser("list", parents=[options], help="查询我提交的工单")
    listing.add_argument("--page-size", metavar="数量", default=10, type=int, help="每页请求条数，默认 10")
    show = actions.add_parser("show", parents=[options], help="查看我提交的指定工单")
    show.add_argument("id", metavar="工单ID", help="工单编号")
    return parser


def table(rows, fields, headings):
    def cell(value):
        return "-" if value is None or value == "" else " ".join(str(value).splitlines()).replace("\t", " ")

    return ["\t".join(headings)] + ["\t".join(cell(row.get(field)) for field in fields) for row in rows]


def _summary(counts, labels):
    return "汇总　" + "　".join(f"{label} {counts[key]}" for key, label in labels.items())


def render_text(result, args):
    if args.command == "auth" and "opened" in result:
        first = "已打开登录窗口" if result["opened"] else "登录窗口已经开着"
        return f"{first}，请在窗口里登录 Zeus。登录后窗口别关（可以最小化），再运行 zeus-cli auth status 确认。"
    if args.command == "auth":
        if not result["authenticated"]:
            return "Zeus 登录无效"
        return f"Zeus 登录有效\n账号 {result['username']}　姓名 {result['realname']}　租户 {result['tenantId']}"
    if args.command == "ticket":
        items = result["items"] if args.action == "list" else [result]
        lines = table(items, ("id", "type", "status_text", "creator"), ("工单 ID", "类型", "状态", "创建人"))
        if args.action == "show" and result.get("auths"):
            lines += table(
                result["auths"], ("repo", "application", "type", "maintainer", "validity", "owner", "leader", "reason"),
                ("仓库", "应用", "权限", "维护者权限", "有效期", "负责人", "主管", "理由"),
            )
        return "\n".join(lines)
    if args.action == "scan":
        rows = [dict(row, status=SCAN_LABELS[row["status"]]) for row in result["items"]]
        lines = table(rows, ("repo", "url", "status"), ("仓库", "探测地址", "结果"))
        lines.append(_summary(result["summary"], SCAN_LABELS))
        if result["file"] is not None:
            lines.append(f"已写入 {result['file']}，申请前请填写 reason")
        return "\n".join(lines)

    rows = [
        dict(row, git_type=GIT_TYPE_LABELS.get(row.get("git_type"), "-"),
             maintainer="是" if row["maintainer"] else "否",
             status=CHECK_LABELS[row["status"]] + ("（已跳过）" if row.get("skipped") else ""))
        for row in result["items"]
    ]
    lines = table(
        rows, ("git_type", "application", "repo", "access", "maintainer", "validity", "status", "owner", "message"),
        ("类型", "应用", "仓库", "权限", "维护者权限", "有效期", "校验结果", "负责人", "说明"),
    )
    lines.append(_summary(result["summary"], CHECK_LABELS))
    no_owner_rows = [row for row in result["items"] if row["status"] == "no_owner"]
    if no_owner_rows:
        lines.append("待补录负责人（可发给运维）")
        lines.extend(table(no_owner_rows, ("repo", "suggested_owner"), ("仓库", "旧租户参考负责人")))
    if args.action == "apply":
        lines.insert(0, f"申请理由　{result['reason']}")
        lines.append("计划哈希　" + (result["plan_hash"] or "未生成"))
        if result.get("duplicates"):
            lines.append("重复工单")
            duplicates = [dict(row, repos=", ".join(row["repos"])) for row in result["duplicates"]]
            lines.extend(table(duplicates, ("id", "status", "repos"), ("工单 ID", "状态", "重叠仓库")))
        if result["mode"] == "submitted":
            lines.append(f"已提交工单 {result['ticket_id']}")
        if "history" in result:
            lines.append(f"提交记录　{result['history']}")
        if "history_warning" in result:
            lines.append(result["history_warning"])
    return "\n".join(lines)


def _emit(result, args):
    if getattr(args, "format", "text") == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(render_text(result, args))


def _run(args, transport):
    if args.command == "gitlab" and args.action == "scan":
        result = scan_repos(args.directory, args.out)
        if result["summary"]["network_error"]:
            return result, "部分仓库遇到网络或探测错误，相关条目未写入申请清单", 5
        return result, None, 0
    if args.command == "ticket":
        if args.action == "list" and args.page_size < 1:
            raise ConfigError("--page-size 必须为正整数")
        if args.action == "show" and not valid_ticket_id(args.id):
            raise ConfigError("工单 ID 格式无效")

    if args.command == "gitlab":
        if args.action == "apply":
            if args.submit and not args.plan:
                raise ConfigError("提交必须同时指定 --submit 和 --plan")
            if args.plan is not None and not args.submit:
                raise ConfigError("--plan 需与 --submit 一起使用")
        manifest = load_manifest(args.file)

    transport = BrowserTransport() if transport is None else transport
    if args.command == "auth" and args.action == "login":
        return {"opened": transport.open_login()}, None, 0
    api = ZeusAPI(transport)
    if args.command == "auth":
        api.ticket_page(page_size=1)
        return {"authenticated": True, **vars(api.user)}, None, 0
    if args.command == "ticket":
        if args.action == "list":
            items = [ticket_view(row) for row in api.my_tickets(page_size=args.page_size)]
            return {"items": items, "count": len(items)}, None, 0
        item = ticket_view(api.my_ticket(args.id), detail=True)
        return dict(item, id=item["id"] or args.id), None, 0
    if args.action == "check":
        result, _ = validate_manifest(api, manifest)
        return result, None, 0
    return apply_manifest(
        api, manifest, skip_invalid=args.skip_invalid, submit=args.submit, expected_hash=args.plan,
    )


def main(argv=None, *, transport=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    try:
        result, error, code = _run(args, transport)
        _emit(result, args)
        if error:
            print(error, file=sys.stderr)
        return code
    except CliError as exc:
        if isinstance(exc, AuthError) and args.command == "auth" and args.action == "status":
            _emit({"authenticated": False}, args)
        print(str(exc), file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("操作已中断", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
