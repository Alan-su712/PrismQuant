"""用本地子进程模拟系统工具的中文输出，绝不调用系统权限命令。"""

import subprocess
import sys
from types import SimpleNamespace

import pytest

from quant_system.research_os.edfs import sandbox


@pytest.mark.parametrize("exists,rc", [(True, 0), (False, 0), (False, 5)])
def test_readonly_query_with_local_bytes(monkeypatch, tmp_path, exists, rc):
    sid = "S-1-15-2-1234"
    target = tmp_path / "研究副本"
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        grant = "/grant" in args
        data = "研究副本 ".encode("gbk") + (sid.encode("ascii") if exists else b"")
        code = f"import sys;sys.stdout.buffer.write({data!r});sys.exit({rc if grant else 0})"
        return subprocess.run([sys.executable, "-I", "-B", "-c", code], **kwargs)

    monkeypatch.setattr(sandbox, "subprocess", SimpleNamespace(run=run))
    if rc:
        with pytest.raises(sandbox.HoldoutAirGapError):
            sandbox._grant_appcontainer_readonly_dir(target, sid)
    else:
        sandbox._grant_appcontainer_readonly_dir(target, sid)
    expected = [["icacls", str(target)]]
    if not exists:
        expected.append(["icacls", str(target), "/grant", f"*{sid}:(OI)(CI)(RX)", "/Q"])
    assert calls == expected
