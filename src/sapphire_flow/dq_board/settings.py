import os
from dataclasses import dataclass


@dataclass(frozen=True, kw_only=True, slots=True)
class BoardSettings:
    api_base_url: str
    api_token: str
    network: str
    overnight_cutoff_hours: float = 12.0
    manual_diff_limit_m: float = 0.10
    signin_issuer: str | None = None
    signin_client_id: str = "sapphire-dashboard"
    signin_api_base_url: str | None = None

    def __post_init__(self) -> None:
        if not self.api_token.strip():
            raise ValueError("api_token must not be empty")
        if self.overnight_cutoff_hours <= 0:
            raise ValueError("overnight_cutoff_hours must be positive")
        if self.manual_diff_limit_m <= 0:
            raise ValueError("manual_diff_limit_m must be positive")
        if (self.signin_issuer is None) != (self.signin_api_base_url is None):
            raise ValueError(
                "signin_issuer and signin_api_base_url must be set together"
            )

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "BoardSettings":
        e = dict(os.environ) if env is None else env
        return cls(
            api_base_url=e["DQ_API_BASE_URL"].rstrip("/"),
            api_token=e["DQ_API_TOKEN"],
            network=e["DQ_NETWORK"],
            overnight_cutoff_hours=float(e.get("DQ_OVERNIGHT_CUTOFF_HOURS", "12")),
            manual_diff_limit_m=float(e.get("DQ_MANUAL_DIFF_LIMIT_M", "0.10")),
            signin_issuer=(e.get("DQ_SIGNIN_ISSUER") or "").rstrip("/") or None,
            signin_client_id=e.get("DQ_SIGNIN_CLIENT_ID") or "sapphire-dashboard",
            signin_api_base_url=(e.get("DQ_SIGNIN_API_BASE_URL") or "").rstrip("/")
            or None,
        )
