import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote, urlsplit

import yaml

from zeus_cli.config import valid_repo
from zeus_cli.errors import CliError, ConfigError

HOSTS = {"gitlab.tongdun.cn", "gitlab.tongdun.com"}
ACCESS_DENIED = re.compile(
    r"authentication failed|access denied|repository not found|project.{0,100}not (?:be found|found)"
    r"|permission denied|could not read username|terminal prompts disabled|用户.*无权|项目不存在|认证失败"
    r"|requested url returned error:\s*(?:401|403|404)\b"
    r"|(?:redirect|location:)[^\r\n]*users/sign_in",
    re.IGNORECASE,
)


def repo_from_origin(origin):
    if "://" in origin:
        try:
            parsed = urlsplit(origin)
            host = parsed.hostname
            path = parsed.path
        except ValueError:
            return None
    else:
        match = re.fullmatch(r"(?:[^@/:\s]+@)?([^/:\s]+):(.+)", origin)
        if not match:
            return None
        host, path = match.groups()
    if host is None or host.lower() not in HOSTS:
        return None
    repo = unquote(path).lstrip("/")
    if repo.endswith(".git"):
        repo = repo[:-4]
    return repo if valid_repo(repo) else None


def _raise_walk_error(error):
    raise ConfigError("无法遍历扫描目录，请检查目录权限") from error


def scan_repos(directory: Path, output=None, runner=None):
    runner = subprocess.run if runner is None else runner
    if not directory.is_dir():
        raise ConfigError("扫描路径必须是可读取的目录")
    if output is not None and (output.exists() or output.is_symlink()):
        raise ConfigError("清单文件已存在，请改用其他 --out 路径")

    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", LC_ALL="C")
    repos = set()
    for root, dirs, files in os.walk(directory, onerror=_raise_walk_error):
        root = Path(root)
        is_repo = ".git" in dirs or ".git" in files
        is_bare = "HEAD" in files and "config" in files and "objects" in dirs and "refs" in dirs
        dirs[:] = (
            [name for name in dirs if name not in (".git", "node_modules") and not (is_bare and name in ("objects", "refs"))]
            if len(root.relative_to(directory).parts) < 4 else []
        )
        if not (is_repo or is_bare):
            continue
        try:
            result = runner(
                ["git", "config", "--local", "--get", "remote.origin.url"],
                cwd=root, env=env, capture_output=True, encoding="utf-8",
                errors="replace", timeout=5, check=False,
            )
        except (subprocess.TimeoutExpired, OSError):
            raise CliError("无法读取本地 Git 仓库的 origin") from None
        if result.returncode == 1 and not result.stderr:
            continue
        if result.returncode:
            raise CliError("读取本地 Git 仓库的 origin 失败")
        repo = repo_from_origin(result.stdout.strip())
        if repo:
            repos.add(repo)

    def probe(repo):
        url = f"https://gitlab.tongdun.com/{repo}.git"
        try:
            result = runner(
                ["git", "-c", "http.followRedirects=false", "-c", "credential.interactive=false", "ls-remote", url],
                cwd=Path.home(), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", errors="replace", timeout=15, check=False,
            )
        except (subprocess.TimeoutExpired, OSError):
            status = "network_error"
        else:
            if result.returncode == 0:
                status = "ok"
            elif ACCESS_DENIED.search(result.stderr):
                status = "inaccessible"
            else:
                status = "network_error"
        return {"repo": repo, "url": url, "status": status}

    with ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(probe, sorted(repos)))

    if output is not None:
        manifest = {"reason": "", "items": [row["repo"] for row in rows if row["status"] == "inaccessible"]}
        try:
            with output.open("x", encoding="utf-8") as stream:
                yaml.safe_dump(manifest, stream, allow_unicode=True, sort_keys=False)
        except FileExistsError:
            raise ConfigError("清单文件已存在，请改用其他 --out 路径") from None
        except OSError:
            raise ConfigError("无法写入清单文件，请检查路径及权限") from None
    return {
        "items": rows,
        "summary": {status: sum(row["status"] == status for row in rows)
                    for status in ("ok", "inaccessible", "network_error")},
        "file": str(output) if output is not None else None,
    }
