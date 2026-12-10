# zeus-cli

通过已登录的 Zeus 浏览器会话查询个人工单，校验 GitLab 仓库并申请权限。

## 安装与登录

需要 Python 3.9+、Git，以及 PATH 中的 `agent-login` 和 `playwright-cli`。运行依赖只有 PyYAML。

```sh
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e .
agent-login https://zeus.tongdun.cn
zeus-cli auth status
```

在打开的窗口中完成登录，并将会话停留在 Zeus 页面。命令通过 `agent-login --live` 找到会话，在页面中向 Zeus 发送同源请求。工具只取 `zeusUser` 的 `username`、`realname` 和 `tenantId`，不会读取、保存或输出 Cookie 或 Token。

## 使用

```sh
zeus-cli gitlab scan ~/Code --out repos-scan.yml
zeus-cli gitlab check --file repos.yml
zeus-cli gitlab apply --file repos.yml
zeus-cli gitlab apply --file repos.yml --submit --plan <预览显示的哈希>
zeus-cli ticket list --page-size 20
zeus-cli ticket show 123
```

所有命令默认输出文本，可加 `--format json` 输出 JSON。结果写入 stdout，错误提示写入 stderr。`ticket list` 自动翻页，`--page-size` 设置每页请求条数。

### 扫描与清单

扫描起始目录及其下四层目录，跳过 `node_modules`，只收集 origin 指向 `gitlab.tongdun.cn` 或 `gitlab.tongdun.com` 的仓库。按组和项目去重后，用八路并发在 `gitlab.tongdun.com` 上执行 `git ls-remote`。报告中的地址剥离了原始凭据。Git 使用本机的 Git 凭据配置，探测期间禁用终端交互。

`--out` 创建新文件，只写入确认访问不到的仓库，并留空 `reason` 供填写。网络或探测错误会单独列出，此时命令返回 5。目标清单已存在时返回 2。

```yaml
reason: 客户项目日常开发与维护
access: rw
validity: sixMonth
maintainer: false
items:
  - app/turing
  - {repo: module/example, access: r, validity: threeMonth}
```

- `reason` 必填，默认权限是 `rw`，有效期是 `sixMonth`，`maintainer` 默认为 `false`。每个条目可覆盖这三项。相同仓库在清单中只能列一次。
- 应用推断要求应用名与项目名相同，且应用生成的仓库地址与 `repo` 完全一致。未匹配时按其它仓库校验。也可用 `application` 指定应用名，指定后地址不匹配会列为校验错误。应用租户在有 `owner__tenant` 时使用该值，缺失时取 `entity`。
- `check` 按清单顺序校验，逐条输出 `ok`、`not_found`、`no_owner` 或 `error`，并汇总。校验报告可完整生成时返回 0，各条仓库结果以报告为准。

### 预览与提交

`apply` 默认预览。任一条目未通过时，命令列出全部校验结果并返回 2。加 `--skip-invalid` 可明确跳过未通过的条目，输出中会标记这些条目。须至少有一条通过才能生成计划哈希。

提交时同时传入 `--submit` 和 `--plan`，如果预览用了 `--skip-invalid`，提交时也要带上。工具重新校验清单，对最终请求体的规范化 JSON 做 SHA-256，比较前 12 位。哈希匹配后重新查询当前用户的工单，遇到等待中、审核中或处理中的 Gitlab 工单包含同一仓库时，列出重叠工单并停止。

发起 POST 前会在 `~/.zeus-cli/history/` 写入提交记录，并在收到结果后更新状态。目录权限为 `0700`，记录文件权限为 `0600`。POST 仅发送一次。超时或响应无法确认成功时，先用 `ticket list` 核对，再决定如何处理。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 命令成功完成 |
| 2 | 参数、清单或计划无效，或命中重复工单 |
| 3 | 登录失效、找不到会话或页面来源不匹配 |
| 4 | 工单不存在或不在当前用户提交的工单中 |
| 5 | 网络、接口或本地操作失败，或提交结果不明 |
| 6 | 查询或浏览器响应格式异常 |
| 130 | 用户中断；POST 进行中被中断按结果不明处理 |

## 接口验证范围

实现以 [接口笔记](docs/api-notes.md) 的「复核更正」为准。本工具的测试使用假传输或假子进程。2026-12-10 已联机验证登录检查、应用列表、仓库校验、工单列表，并成功提交过一张含 29 个应用仓库的工单（无需额外的 CSRF 或认证头）。应用补查接口、工单详情、其它仓库条目的提交及审批完成后的状态尚未联机验证。仅在收到带有效工单 `id` 的成功响应时报告提交成功。

```sh
python3 -m pip install pytest
python3 -m pytest -q
PYTHONPATH=src python3 -m zeus_cli.main --help
```
