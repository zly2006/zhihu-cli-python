from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class CliError(Exception):
    code: str
    message: str
    exit_code: int
    action_url: str | None = None

    def payload(self) -> dict[str, object]:
        detail: dict[str, object] = {
            "source": "cli",
            "code": self.code,
            "message": self.message,
        }
        if self.action_url:
            detail["action_url"] = self.action_url
        return {"ok": False, "error": detail}


def invalid(message: str) -> CliError:
    return CliError("INVALID_ARGUMENT", message, 2)
