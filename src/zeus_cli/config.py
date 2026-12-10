from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yaml

from zeus_cli.errors import ConfigError

REPO_PART = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
REPO_PATTERN = re.compile(rf"{REPO_PART}(?:/{REPO_PART})+")


@dataclass(frozen=True)
class RepoItem:
    repo: str
    application: Optional[str]
    git_type: Optional[str]
    access: str
    validity: str
    maintainer: bool


@dataclass(frozen=True)
class Manifest:
    reason: str
    items: list[RepoItem]


class ManifestLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        self.flatten_mapping(node)
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                raise ConfigError("清单含有非法或重复的字段名")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def valid_repo(value):
    return isinstance(value, str) and bool(REPO_PATTERN.fullmatch(value)) and not value.endswith(".git")


def _options(values, context, defaults):
    access = values.get("access", defaults[0])
    validity = values.get("validity", defaults[1])
    maintainer = values.get("maintainer", defaults[2])
    if access not in ("r", "rw"):
        raise ConfigError(f"{context}的 access 必须为 r 或 rw")
    if validity not in ("threeMonth", "sixMonth"):
        raise ConfigError(f"{context}的 validity 必须为 threeMonth 或 sixMonth")
    if type(maintainer) is not bool:
        raise ConfigError(f"{context}的 maintainer 必须为布尔值")
    return access, validity, maintainer


def load_manifest(path: Path) -> Manifest:
    try:
        with path.open(encoding="utf-8") as stream:
            data = yaml.load(stream, Loader=ManifestLoader)
    except (OSError, UnicodeError, yaml.YAMLError, RecursionError):
        raise ConfigError("无法读取清单，请检查路径、编码及 YAML 格式") from None
    if not isinstance(data, dict) or data.keys() - {"reason", "access", "validity", "maintainer", "items"}:
        raise ConfigError("清单包含非法的顶层字段或结构")
    reason = data.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise ConfigError("请在清单中填写非空的 reason")
    defaults = _options(data, "清单", ("rw", "sixMonth", False))
    values = data.get("items")
    if not isinstance(values, list) or not values:
        raise ConfigError("清单的 items 必须是非空列表")

    items = []
    seen = set()
    for index, value in enumerate(values, 1):
        context = f"第 {index} 条"
        if isinstance(value, str):
            value = {"repo": value}
        if not isinstance(value, dict) or value.keys() - {"repo", "application", "git_type", "access", "validity", "maintainer"}:
            raise ConfigError(f"{context}包含非法字段或结构")
        repo = value.get("repo")
        repo = repo.strip() if isinstance(repo, str) else repo
        if not valid_repo(repo):
            raise ConfigError(f"{context}的 repo 必须为组/项目，且省略 .git")
        if repo in seen:
            raise ConfigError(f"清单包含重复仓库 {repo}")
        seen.add(repo)
        application = value.get("application")
        if "application" in value and (
            not isinstance(application, str) or not re.fullmatch(REPO_PART, application)
        ):
            raise ConfigError(f"{context}的 application 必须为有效的应用名")
        git_type = value.get("git_type")
        if "git_type" in value and git_type not in ("app", "normal"):
            raise ConfigError(f"{context}的 git_type 必须为 app 或 normal")
        if git_type == "normal" and application is not None:
            raise ConfigError(f"{context}指定 git_type 为 normal 时不能同时填写 application")
        items.append(RepoItem(repo, application, git_type, *_options(value, context, defaults)))
    return Manifest(reason.strip(), items)
