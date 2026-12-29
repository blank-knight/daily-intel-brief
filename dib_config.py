"""轻量配置层(零依赖):真实环境变量 > 仓库根目录 .env(K=V 每行) > 代码默认值。
公开版开箱即跑:18个免费源全通;可选能力(Monid/书签专栏/TikHub)按配置就位即启用。"""
import os
from pathlib import Path

ROOT = Path(__file__).parent


def _load_dotenv() -> dict:
    p = ROOT / ".env"
    if not p.exists():
        return {}
    env = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


_CACHE = _load_dotenv()


def cfg(key: str, default: str = "") -> str:
    """读取配置:环境变量优先,其次 .env,最后默认值。"""
    v = os.environ.get(key) or _CACHE.get(key)
    return v if v else default
