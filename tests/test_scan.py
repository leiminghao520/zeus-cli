import subprocess

import pytest
import yaml

from zeus_cli.errors import ConfigError
from zeus_cli.scan import scan_repos


def test_scan_deduplicates_sanitizes_limits_depth_and_excludes_network(tmp_path):
    origins = {
        "first": "https://dummy-user:dummy-secret@gitlab.tongdun.cn/app/turing.git",
        "second": "git@gitlab.tongdun.com:app/turing.git",
        "worktree": "ssh://git@gitlab.tongdun.com/module/net.git",
        "nested/a/b/level4": "https://gitlab.tongdun.cn/a/subgroup/project.git",
        "nested/a/b/c/level5": "https://gitlab.tongdun.cn/app/too-deep.git",
        "node_modules/hidden": "https://gitlab.tongdun.cn/app/ignored.git",
        "other": "https://gitlab.tongdun.com.example.org/app/external.git",
    }
    for directory in origins:
        dotgit = tmp_path / directory / ".git"
        if directory == "worktree":
            dotgit.parent.mkdir()
            dotgit.write_text("gitdir: 示例", encoding="utf-8")
        else:
            dotgit.mkdir(parents=True)
    probed = []
    def runner(args, **kwargs):
        assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
        if args[1] == "config":
            key = kwargs["cwd"].relative_to(tmp_path).as_posix()
            assert key not in ("nested/a/b/c/level5", "node_modules/hidden")
            return subprocess.CompletedProcess(args, 0, origins[key], "")
        assert "ls-remote" in args and kwargs["timeout"] > 0
        url = args[-1]
        probed.append(url)
        if url.endswith("/app/turing.git"):
            return subprocess.CompletedProcess(args, 128, "", "fatal: The requested URL returned error: 403")
        if url.endswith("/module/net.git"):
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        return subprocess.CompletedProcess(args, 0, "", "")

    output = tmp_path / "repos.yml"
    result = scan_repos(tmp_path, output, runner=runner)
    assert result["summary"] == {"ok": 1, "inaccessible": 1, "network_error": 1}
    assert sorted(probed) == [
        "https://gitlab.tongdun.com/a/subgroup/project.git",
        "https://gitlab.tongdun.com/app/turing.git",
        "https://gitlab.tongdun.com/module/net.git",
    ]
    assert "dummy-secret" not in repr(result)
    assert yaml.safe_load(output.read_text(encoding="utf-8")) == {"reason": "", "items": ["app/turing"]}
    with pytest.raises(ConfigError, match="已存在"):
        scan_repos(tmp_path, output, runner=runner)
