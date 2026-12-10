import subprocess

import pytest


@pytest.fixture(autouse=True)
def forbid_real_subprocess(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("测试必须使用假 subprocess")

    monkeypatch.setattr(subprocess, "run", fail)
