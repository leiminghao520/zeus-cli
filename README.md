# zeus-cli

在终端里批量申请 GitLab 仓库权限，不用在 Zeus 页面上一条条填。

它能做三件事：

- 扫描本地代码目录，找出新 GitLab（`gitlab.tongdun.com`）上你访问不到的仓库
- 把这些仓库合成一张“Gitlab 权限申请”工单，先预览再提交
- 查看自己提交的工单和审批状态

请求都通过你自己登录的浏览器窗口发出，用的是你本人的 Zeus 权限。工具不读取、不保存 Cookie、Token 或密码。

## 安装

目前支持 macOS，需要连上公司网络。先装好：

| 依赖 | 说明 |
| --- | --- |
| Google Chrome | 用来登录 Zeus |
| Python 3.9 以上 | 运行本工具 |
| Node.js 20 以上 | 运行 playwright-cli |
| Git | 扫描和下载仓库 |

然后依次运行：

```bash
npm install -g @playwright/cli@0.1.25
```

```bash
git clone https://github.com/leiminghao520/zeus-cli.git
```

```bash
cd zeus-cli && python3 -m venv .venv && .venv/bin/pip install .
```

```bash
source .venv/bin/activate
```

每次新开终端，都要在 `zeus-cli` 目录里重新运行最后一条，才能直接用 `zeus-cli` 命令。

## 登录

```bash
zeus-cli auth login
```

在弹出的 Chrome 窗口里登录，登录完停在 Zeus 页面。**用完之前别关这个窗口**，可以最小化。然后确认：

```bash
zeus-cli auth status
```

看到“Zeus 登录有效”和自己的账号就可以了。

## 申请仓库权限

### 1. 扫描出没权限的仓库

把 `~/Code` 换成你放代码的目录：

```bash
zeus-cli gitlab scan ~/Code --out repos.yml
```

扫描靠本机 Git 判断能不能访问，所以要先能用 HTTPS 拉取 `gitlab.tongdun.com` 的代码。没配置过的话，所有仓库都会显示“访问不到”。

### 2. 修改清单

打开 `repos.yml`，填上申请理由，删掉不需要的仓库。也可以不扫描，自己照着写：

```yaml
reason: 客户项目日常开发维护    # 必填，审批人会看到
access: rw                     # rw 读写，r 只读
validity: sixMonth             # sixMonth 六个月，threeMonth 三个月
maintainer: false              # 是否申请 maintainer
items:
  - app/turing                 # 组名/项目名（自动识别应用仓库或其它仓库）
  - {repo: app/bifrost, access: r}   # 单独给某个仓库改权限
  - {repo: app/example-api, application: example}  # 仓库名与应用名不同或重名时可显式指定
  - {repo: ent/example-lib, git_type: normal}       # 可选强制指定类型：app 或 normal
```

### 3. 预览

```bash
zeus-cli gitlab apply --file repos.yml
```

这一步不会提交。它会逐个核对仓库，列出负责人，最后给出一个计划哈希：

```text
汇总　通过 29　未迁移或不存在 0　缺少负责人 0　校验错误 0
计划哈希　a94c1a6f45df
```

有仓库没通过时会停下，处理办法见[常见问题](#常见问题)。

### 4. 提交

确认预览无误后，带上哈希提交。**提交后会立刻给各仓库负责人发审批**：

```bash
zeus-cli gitlab apply --file repos.yml --submit --plan 预览里的哈希
```

清单在预览之后变过，哈希就对不上，工具会拒绝提交，重新预览即可。如果已有审批中的工单包含相同仓库，也会拒绝，避免重复打扰审批人。

### 5. 查进度

```bash
zeus-cli ticket list
```

审批通过后，把本地仓库换到新地址：

```bash
git remote set-url origin https://gitlab.tongdun.com/app/turing.git
```

## 命令一览

| 命令 | 作用 |
| --- | --- |
| `zeus-cli auth login` | 打开登录窗口 |
| `zeus-cli auth status` | 检查登录是否有效 |
| `zeus-cli gitlab scan 目录 [--out 清单]` | 找出访问不到的仓库 |
| `zeus-cli gitlab check --file 清单` | 只核对仓库，不生成申请 |
| `zeus-cli gitlab apply --file 清单` | 预览申请 |
| `zeus-cli gitlab apply --file 清单 --submit --plan 哈希` | 提交申请 |
| `zeus-cli ticket list` | 查看我提交的工单 |
| `zeus-cli ticket show 工单号` | 查看工单详情 |

都可以加 `--format json` 输出 JSON，方便脚本或 AI 工具调用。

## 常见问题

**提示登录失效，或没有打开的登录窗口**
运行 `zeus-cli auth login` 重新登录，并确认窗口停在 Zeus 页面。

**仓库显示“未迁移或不存在”**
Zeus 上没有这个仓库，多半是还没迁移，或组名、项目名写错了。先核对名称，再找运维。

**仓库显示“缺少负责人”**
Zeus 找不到审批人，需要请运维给仓库加负责人。对于“其它仓库”，通常是因为 `tongdun` 租户的仓库管理表尚未从旧租户 `xiaodun` 同步负责人；工具会自动反查 `xiaodun` 的原负责人并在结果中列出“待补录负责人”清单，可直接发给运维批量补录。

**想先申请能通过的那些**
预览和提交都加上 `--skip-invalid`，没通过的会被跳过并列出来。

**提示“结果不明”**
先用 `zeus-cli ticket list` 看工单是否已经生成，确认没有再重新提交。工具不会自动重试。

**扫描时提示清单已存在**
工具不会覆盖已有文件，换个文件名即可。

## 已知限制

- 登录检查、仓库核对、应用仓库的提交和工单列表，已在 `tongdun` 租户下实际用过；其他租户没试过。
- 不在 Zeus 应用列表里的仓库会按“其它仓库”申请。当前 `tongdun` 租户已配置负责人的“其它仓库”校验接口已实测通过；“其它仓库”的工单提交写接口仍待实测。
- 不支持 Windows；Linux 没试过。

## 开发

```bash
.venv/bin/pip install -e . pytest && .venv/bin/python -m pytest -q
```

测试不会访问 Zeus。接口说明见 [docs/api-notes.md](docs/api-notes.md)。

退出码：`0` 成功，`2` 参数、清单或计划有问题，`3` 登录失效，`4` 工单不存在，`5` 网络或接口失败、提交结果不明，`6` 响应格式异常，`130` 用户中断。
