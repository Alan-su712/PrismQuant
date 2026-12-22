"""在收集测试模块前隔离运行目录，避免首次导入时缓存真实路径。"""

import os
import tempfile
from pathlib import Path

_session = tempfile.TemporaryDirectory(prefix="pq_tests_", ignore_cleanup_errors=True)
_root = Path(_session.name).resolve()
os.environ["PRISMQUANT_RUNTIME_DIR"] = str(_root / "runtime")
os.environ["PRISMQUANT_SECRETS_DIR"] = str(_root / "secrets")
os.environ["PRISMQUANT_VAULT_PATH"] = str(_root / "secrets" / "sovereign-vault.pqv")
