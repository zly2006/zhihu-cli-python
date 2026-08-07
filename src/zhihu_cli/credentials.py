from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from dotenv import dotenv_values, set_key, unset_key

from .errors import CliError

ENV_NAME = "ZHIHU_ACCESS_SECRET"
VERIFIED_AT_NAME = "ZHIHU_ACCESS_SECRET_VERIFIED_AT"
ENV_FILE_NAME = "ZHIHU_CLI_ENV_FILE"


@dataclass(frozen=True, slots=True)
class Credential:
    secret: str
    source: str


def env_file_path() -> Path:
    configured = os.environ.get(ENV_FILE_NAME)
    return Path(configured).expanduser().resolve() if configured else (Path.cwd() / ".env").resolve()


def _dotenv() -> dict[str, str | None]:
    path = env_file_path()
    return dict(dotenv_values(path)) if path.is_file() else {}


def resolve() -> Credential:
    if ENV_NAME in os.environ:
        secret = os.environ[ENV_NAME].strip()
        if secret:
            return Credential(secret, "environment")
        raise CliError("AUTH_INVALID", f"{ENV_NAME} 为空", 3)
    secret = (_dotenv().get(ENV_NAME) or "").strip()
    if secret:
        return Credential(secret, "dotenv")
    raise CliError(
        "AUTH_REQUIRED",
        f"请设置 {ENV_NAME} 环境变量或写入 .env",
        3,
        "https://developer.zhihu.com/profile",
    )


def save(secret: str) -> Path:
    path = env_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    path.chmod(0o600)
    verified_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    set_key(path, ENV_NAME, secret, quote_mode="always")
    set_key(path, VERIFIED_AT_NAME, verified_at, quote_mode="always")
    path.chmod(0o600)
    return path


def delete() -> Path:
    path = env_file_path()
    if path.is_file():
        unset_key(path, ENV_NAME)
        unset_key(path, VERIFIED_AT_NAME)
    return path


def mask(secret: str) -> str:
    if len(secret) <= 8:
        return "*" * len(secret)
    return f"{secret[:4]}...{secret[-4:]}"


def status() -> dict[str, object]:
    values = _dotenv()
    env_secret = os.environ.get(ENV_NAME, "").strip()
    dotenv_secret = (values.get(ENV_NAME) or "").strip()
    credential = (
        Credential(env_secret, "environment")
        if env_secret
        else Credential(dotenv_secret, "dotenv")
        if dotenv_secret
        else None
    )
    result: dict[str, object] = {
        "ok": True,
        "environment_set": bool(env_secret),
        "dotenv_configured": bool(dotenv_secret),
        "dotenv_path": str(env_file_path()),
        "source": credential.source if credential else "none",
        "masked": mask(credential.secret) if credential else "",
        "verification": "not_performed",
        "environment_shadows_dotenv": bool(env_secret and dotenv_secret),
    }
    verified_at = values.get(VERIFIED_AT_NAME)
    if verified_at:
        result["last_verified_at"] = verified_at
    return result
