"""配置加载：.env（环境/密钥）+ .properties（业务参数，key=value）。

加载顺序见 docs/05-配置/配置项.md：已存在的环境变量优先，其次 .env，最后 .properties。
业务参数按模块拆分：models / search / task / knowledge 四份 .properties 合并为一张扁平表。
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# backend/ 目录（app/ 的上一级）
BACKEND_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_DIR = BACKEND_ROOT / "config"

# 业务参数文件（键全局唯一，靠前缀区分模块）
# P6 起模型清单以数据库注册表为唯一真相源，models.properties 仅由迁移脚本读取后归档。
PROPERTY_FILES = (
    "model_anchors.properties",
    "search.properties",
    "task.properties",
    "knowledge.properties",
    "vector.properties",
    "gateway.properties",
)


def _parse_properties(path: Path) -> dict[str, str]:
    """解析 key=value 文件，忽略空行与 # / ! 注释。"""
    data: dict[str, str] = {}
    if not path.is_file():
        return data
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("!"):
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        data[key.strip()] = value.strip()
    return data


class Config:
    """配置对象：环境/密钥 + 业务参数。通过 get_config() 获取单例。"""

    def __init__(self, env_file: Path | None = None, config_dir: Path | None = None) -> None:
        self.config_dir = Path(config_dir or os.getenv("AURAFLOW_CONFIG_DIR") or DEFAULT_CONFIG_DIR)
        env_path = env_file or (BACKEND_ROOT / ".env")
        if env_path.is_file():
            # override=False：容器/系统已注入的环境变量优先
            load_dotenv(env_path, override=False)

        # 业务参数（.properties 合并）
        self.properties: dict[str, str] = {}
        for name in PROPERTY_FILES:
            self.properties.update(_parse_properties(self.config_dir / name))
        self._overrides: dict[str, str] = {}

        # 安全（JWT 密钥与管理员口令哈希为必填项，缺失时由启动日志告警，认证阶段启用）
        self.jwt_secret = os.getenv("AURAFLOW_JWT_SECRET")
        self.jwt_access_ttl_s = int(os.getenv("AURAFLOW_JWT_ACCESS_TTL_S", "7200"))
        self.jwt_refresh_ttl_s = int(os.getenv("AURAFLOW_JWT_REFRESH_TTL_S", "604800"))
        # API Key HMAC 独立用途密钥；缺失时不能安全创建/校验 Key。
        self.api_key_pepper = os.getenv("AURAFLOW_API_KEY_PEPPER")
        self.admin_username = os.getenv("AURAFLOW_ADMIN_USERNAME", "admin")
        self.admin_password_hash = os.getenv("AURAFLOW_ADMIN_PASSWORD_HASH")

        # 外部已部署服务（Ollama / SearXNG，仅连接）
        # 对话/推理与向量模型可部署为两个独立 Ollama 实例；未单独配置时回落到同一地址。
        self.ollama_base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
        self.ollama_embed_base_url = os.getenv(
            "OLLAMA_EMBED_BASE_URL", self.ollama_base_url
        ).rstrip("/")
        self.searxng_base_url = os.getenv("SEARXNG_BASE_URL", "http://localhost:8080").rstrip("/")

        # 数据库
        self.database_url = os.getenv("DATABASE_URL", "sqlite:///./data/auraflow.db")

        # 运行时
        self.log_level = os.getenv("LOG_LEVEL", "INFO").upper()
        self.log_format = os.getenv("LOG_FORMAT", "json").lower()

        # 就绪探针
        self.mem_min_available_mb = int(os.getenv("AURAFLOW_MEM_MIN_AVAILABLE_MB", "1536"))
        self.ready_probe_timeout_s = float(os.getenv("AURAFLOW_READY_PROBE_TIMEOUT_S", "2.0"))

    @property
    def async_database_url(self) -> str:
        """转换为 SQLAlchemy 异步驱动 URL。"""
        url = self.database_url
        if url.startswith("sqlite+aiosqlite://"):
            return url
        if url.startswith("sqlite://"):
            return url.replace("sqlite://", "sqlite+aiosqlite://", 1)
        return url

    @property
    def is_secret_configured(self) -> bool:
        """密钥配置是否完整（认证阶段使用）。"""
        return bool(self.jwt_secret) and bool(self.admin_password_hash)

    # ---- .properties 访问器 ----

    def get(self, key: str, default: str | None = None) -> str | None:
        if key in self._overrides:
            return self._overrides[key]
        return self.properties.get(key, default)

    def default_of(self, key: str) -> str | None:
        """properties 文件中的原始值，供参数页显示默认值。"""
        return self.properties.get(key)

    def set_override(self, key: str, value: str) -> None:
        self._overrides[key] = str(value)

    def clear_override(self, key: str) -> None:
        self._overrides.pop(key, None)

    def overrides(self) -> dict[str, str]:
        return dict(self._overrides)

    def get_int(self, key: str, default: int = 0) -> int:
        value = self.get(key)
        if value is None:
            return default
        try:
            return int(value)
        except ValueError:
            return default

    def get_float(self, key: str, default: float = 0.0) -> float:
        value = self.get(key)
        if value is None:
            return default
        try:
            return float(value)
        except ValueError:
            return default

    def get_bool(self, key: str, default: bool = False) -> bool:
        value = self.get(key)
        if value is None:
            return default
        return value.strip().lower() in {"1", "true", "yes", "on"}


_config: Config | None = None


def get_config() -> Config:
    """获取配置单例。"""
    global _config
    if _config is None:
        _config = Config()
    return _config


def reset_config() -> None:
    """重置配置单例（测试用）。"""
    global _config
    _config = None
