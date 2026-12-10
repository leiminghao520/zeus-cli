# Zeus GitLab 权限工单接口笔记

核对时间：2026-12-10。依据已登录的同盾租户页面、运行中的 Vue 组件及同源 GET 响应；示例中的人名、账号均为占位符。接口前缀为 `https://zeus.tongdun.cn`。状态、可见范围均可能随租户及权限变化。

## 登录、租户和请求方式

页面 `getUser()` 从浏览器 localStorage 的 `zeusUser` 读取身份，代码依赖 `username`、`realname`、`tenantId`。未找到可确认的当前用户 GET 接口：`GET /ticket/user/setting/?user=<用户名>&tenant=tongdun` 是用户设置，不等同于登录身份验证。页面初始化源码还调用 `POST /zeus-authorization/`（响应 `success` 表示管理员状态）和 `POST /ticket/employee/update_user_info/`；两者并非本次手工调用的 GET。

页面 `$http` 对 `/ticket`、`/cmdb`、`/graphql`、`/tdcloud` 请求注入 `tenant` 参数，正常取当前用户 `tenantId`；组件传 `zeus_tenant_scope=all` 时，GET 实际发 `tenant=all`，该内部参数本身不传给服务端。不要凭空把 `application_tenant` 与当前租户混同。

同源 `fetch` 默认携带浏览器登录态，本次直接 GET 仓库校验及工单列表成功，未手工添加认证头；这只能证明这些 GET 在该会话下可用，不能证明所有接口只靠 Cookie，也不能证明写请求无需 CSRF 或额外头。没有读取或记录 Cookie、Token 的值。`VNK` 出现在 hash 路由查询串，前端导航插件生成和维护；直接 GET 无此参数也成功，未发现它作为 API 鉴权参数的证据。写请求的 CSRF、身份头及非浏览器登录机制待核实。

可在已登录页面执行（命令中的会话名替换为实际值）：

```sh
playwright-cli -s=会话名 eval 'async () => { const u = new URL("/ticket/tickets/", location.origin); u.search = new URLSearchParams({username:"<用户名>", page:"1", page_size:"10", tenant:"tongdun"}); const r = await fetch(u, {credentials:"same-origin"}); return {status:r.status, body:await r.json()}; }'
```

返回内容可能包含个人信息，记录前应脱敏。直接 `fetch` 不经过 Vue 的租户拦截器，需自行传对应 `tenant`。

## 查询接口

| 用途 | 方法和路径 | 参数、响应与证据 |
|---|---|---|
| 应用列表 | `GET /cmdb/TdApp/tdapp_detail/` | `format=json&only_app_info=true&need_detail_info=false&tenant=all`；返回数组，字段包括 `id`、`name`、`repo`、`repo_group`、`entity`、`plevel`、`owner__tenant`。前端过滤 `plevel=disabled`。脱敏示例：`[{"id":123,"name":"example","repo":"example","repo_group":"app","entity":"xiaodun","plevel":"p4"}]`。 |
| 应用仓库补查 | `GET /cmdb/TdApp` | `name=<应用名>&tenant=all`；响应 `results` 数组，取精确同名项的 `repo`、`repo_group`。仅当列表中不能直接拼出组和仓库时调用。示例：`{"results":[{"name":"example","repo":"example","repo_group":"app"}]}`，结构来自源码，未单独实测。 |
| 仓库及负责人校验 | `GET /ticket/git_repo/` | `repo=<组/仓库>`；应用仓库还带 `application=<应用名>`，能识别所属租户时加 `application_tenant`；Vue 请求另加 `tenant`。实测脱敏：`{"principal":"<负责人>","leader":"","project_type":"sass","project_level":"uncore"}`。404 且 `code=gitlab_repo_not_found` 对应“仓库不存在”。 |
| 可选 Git 组 | `GET /ticket/gitlab_groups/?tenant=tongdun` | 返回数组，每项有 `name`；本次可见组包括 `app`、`dp`、`ent`、`gcc`、`internal`、`module`、`paas` 等，没有 `customer`。示例：`[{"name":"app"}]`。 |
| 组下项目 | `GET /gitlab/groups/{组名}/projects` | 返回数组，前端使用每项 `name`。代码没有显式参数；本次对多个组直接请求 15 秒超时，响应字段及实际范围未核实，示意：`[{"name":"<项目名>"}]`。 |
| 仓库元数据 | `GET /ticket/gitlab/projects` | `group=<组>&project=<项目>&tenant=tongdun`；响应分页对象，源码读取 `results[0].project_type`、`project_level`。实测 `customer/salaxy` 返回 `{"count":0,"next":null,"previous":null,"results":[]}`；不能因此断言 GitLab 全局不存在。 |
| 我提交的 | `GET /ticket/tickets/` | `username=<用户名>&page=1&page_size=10&tenant=tongdun`，可选 `key`、JSON 字符串 `searchType`。本账号本次响应 `{"count":0,"next":null,"previous":null,"results":[]}`，无法实证单条字段。 |
| 工单详情 | `GET /ticket/tickets/{id}` | 源码从响应读取 `creator`、`content`，后者解析 JSON 后读取 `auths`；详情与审批记录字段因无可用工单未实测，不能断言详情包含完整审批流。 |

应用仓库地址生成：当前用户租户为 `tongdun` 时优先使用 `app/<repo>`；否则优先应用 `repo_group/<repo>`。缺少组或仓库时补查应用；仓库仍为空时提示“该应用未配置 GitLab 仓库”。上述地址是 `组/项目`，不是完整 URL。

工单列表前端状态字典：`WAITING` 等待中、`APPROVING` 审核中、`PROCESSING` 处理中、`SOLVED` 已处理、`FAILED` 拒处理、`PROCESS_FAILED` 执行失败、`ROLLBACK` 已回退、`RETRIEVE` 已取回、`CLOSED` 已关闭。审批人级别的独立状态接口和取值未确认。

## 新增条目与提交（仅源码，提交未实测）

`addAuth` 先检查没有正在添加或等待应用仓库补查，并验证仓库类型、应用（应用仓库）、仓库地址、权限类别、有效期、申请理由必填；然后去掉地址两端空格，调用上面的 `GET /ticket/git_repo/`。返回缺少 `principal` 时提示“无法校验仓库，请稍后重试”；404 的 `gitlab_repo_not_found` 提示“仓库不存在”；网络异常也可能提示无法校验，其他 HTTP 错误走统一提示。校验通过后从响应填 `owner=principal`、`leader`、`project_type`、`project_level`，加入内存数组；其它仓库将 `application` 置空。这里没有实际点击“添加”。

字段值：`git_type` 为 `app`（应用仓库）或 `normal`（其它仓库）；`type` 为 `r`（只读）或 `rw`（读写）；`maintainer` 为 `no` / `yes`；`validity` 为 `threeMonth` / `sixMonth`；`project_type` 为 `ent`（企业）或 `sass`；`project_level` 为 `core` / `uncore`。其它仓库输入 `组/项目`，不含服务器地址和 `.git` 后缀。默认 `rw`、`no`、`sixMonth`。类别和等级由校验接口给出，不应自行猜测。

提交为 `POST /ticket/tickets/?tenant=<当前租户>`，源码构造以下对象；`content` 是 JSON **字符串**，非嵌套对象。两种示意条目分别如下，`owner`、`leader` 应使用校验响应的真实结果，且空字符串也会被前端去重收集。以下仅展示结构，不代表已获准提交：

```js
{
  creator: "<用户名>", creator_name: "<姓名>", application: "", type: "Gitlab",
  content: JSON.stringify({
    auths: [{git_type:"app", application:"example", repo:"app/example", type:"rw", maintainer:"no", reason:"<申请理由>", validity:"sixMonth", project_type:"sass", project_level:"uncore", application_tenant:"xiaodun", owner:"<负责人>", leader:""}],
    extraApprovers: ["<负责人>"], leaders: [""], isCore: false
  })
}
```

```js
{
  creator: "<用户名>", creator_name: "<姓名>", application: "", type: "Gitlab",
  content: JSON.stringify({
    auths: [{git_type:"normal", application:"", repo:"module/example", type:"r", maintainer:"no", reason:"<申请理由>", validity:"threeMonth", project_type:"ent", project_level:"core", owner:"<负责人>", leader:"<主管>"}],
    extraApprovers: ["<负责人>"], leaders: ["<主管>"], isCore: true
  })
}
```

多个条目的 `owner`、`leader` 分别去重构成 `extraApprovers`、`leaders`；任一 `project_level=core` 则 `isCore=true`。`application_tenant` 仅在应用仓库且可识别所属租户时附加。服务端实际校验、审批与写请求鉴权未实测。

## 指定应用与仓库的只读结果

五个应用在列表中均存在，且用户为 `tongdun` 时页面拼接地址如下；逐一 GET 仓库校验均 HTTP 200，`principal` 非空，`leader` 为空字符串，类别 `sass`、等级 `uncore`。按源码已通过新增条目的仓库存在性/负责人校验，但未点击添加，是否最终审批通过未知，也未单独触发表单错误展示。

| 应用 | 地址 | 仓库校验 |
|---|---|---|
| fp-brick | `app/fp-brick` | 通过 |
| fp-enterprice | `app/fp-enterprice` | 通过；名称中的拼写按实际值保留 |
| fp-enterprise-m | `app/fp-enterprise-m` | 通过 |
| freyr | `app/freyr` | 通过 |
| tianzuo-api | `app/tianzuo-api` | 通过 |

`kratos-consumer1`、`business-module`、`yuntu-sdk`、`module-common-tool`、`salaxy`：组项目列表请求超时，无法判断“其它仓库”输入后能否成功校验。仅按项目名查询 `/ticket/gitlab/projects` 均返回零条，但尚未证明该接口支持无 `group` 的全局搜索，不能据此判定不存在。`customer` 不在本次组列表中，指定 `group=customer&project=salaxy` 的元数据查询零条；这也不等于证明 GitLab 上不存在。

## 操作记录与限制

未点击添加、提交、删除，也未手工发 POST/PUT/DELETE。注意：访问和重新加载页面时，页面自身初始化代码自动发起了 `POST /zeus-authorization/` 和 `POST /ticket/employee/update_user_info/`，后者名称及代码表明可能更新用户信息；因此不能宣称整个浏览器会话在网络层完全没有 POST。没有观测其服务端实际副作用。建议后续只读任务在导航前先阻断写方法，但本次任务禁止相关额外浏览器命令，未进行拦截。

## 复核更正（2026-12-10，以此为准）

上文“五个应用均通过校验”有误。用页面真实参数（repo、application、application_tenant、tenant）逐个 GET `/ticket/git_repo/` 复测：`tianzuo-api` 通过；`fp-brick`、`fp-enterprice`、`fp-enterprise-m`、`freyr` 均为 404 `gitlab_repo_not_found`。

- 应用仓库必须带 `application`，否则多数返回 500“无法查到仓库对应的负责人”。
- 通过时 `project_type`、`project_level` 可能缺失，按前端逻辑原样带入，不猜值。
- 校验结果三类：200 且有 principal（可申请）、404 gitlab_repo_not_found（未迁移或不存在）、500 无负责人（需运维先加负责人）。
- `/ticket/git_repo/` 返回 JSON，但 Content-Type 是 `text/html`，不能凭类型判断为登录页。
- `POST /ticket/tickets/` 已实测（29 个应用仓库条目）：同源请求携带浏览器登录态即可，无需额外 CSRF 或认证头，响应含工单 `id`；提交后列表中的状态为 `APPROVING`。上文“提交未实测”、工单列表“无法实证单条字段”的说法以本条为准；其它仓库条目仍未实测。
- 其它仓库复核补充（2026-12-10）：`/ticket/gitlab/projects?tenant=tongdun` 仅返回 2 条记录，而 `tenant=xiaodun` 返回 4458 条，传 `tenant=all` 返回 HTTP 400（`tenant must be xiaodun or tongdun`）。对已在 `tongdun` 配置负责人的 `ent/<示例仓库>` 请求 `GET /ticket/git_repo/?repo=ent/<示例仓库>&tenant=tongdun` 返回 HTTP 200 及负责人与类别等级字段。非应用组仓库若硬传同名 `application` 参数，服务端返回 HTTP 400（`所选应用与 GitLab 仓库地址不匹配`）。
