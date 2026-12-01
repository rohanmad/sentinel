from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class DetectionSettings(BaseSettings):
    """Thresholds for the interference detector. Defaults follow published methods (gpsjam, navwar)."""

    model_config = SettingsConfigDict(env_prefix="SENTINEL_DET_", extra="ignore")

    h3_resolution: int = 4
    window_seconds: int = 30 * 60
    min_altitude_ft: int = 1000
    nic_good_min: int = 7
    nacp_good_min: int = 8
    # Degraded reports count only for this long after a good->degraded transition, so the
    # receiver's recovery tail after leaving the interference does not paint distant cells.
    onset_window_seconds: int = 20 * 60
    flight_gap_seconds: int = 30 * 60
    min_aircraft_per_cell: int = 3

    open_pct: float = 10.0
    close_pct: float = 5.0
    min_bad_aircraft: int = 2
    confirm_ticks: int = 2
    close_grace_seconds: int = 10 * 60
    merge_ring: int = 2
    attach_distance_nm: float = 150.0

    spoof_max_speed_kt: float = 1200.0
    spoof_min_jump_nm: float = 5.0
    spoof_min_aircraft: int = 2
    spoof_max_duration_seconds: int = 2 * 3600


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SENTINEL_", env_file=".env", extra="ignore")

    database_url: str = "postgresql://sentinel:sentinel@localhost:5433/sentinel"
    redis_url: str = "redis://localhost:6379/0"

    # Comma-separated keys of sentinel.sources.readsb.SOURCES.
    sources: str = "adsb.fi"
    poll_interval_seconds: float = 30.0
    # Caps every source's request rate below its default when set.
    max_requests_per_second: float | None = None
    # Feed operators ask for a contact; deployments should append a URL or email.
    user_agent: str = "sentinel-gnss-monitor/0.1"
    regions: str = "default"

    tick_seconds: float = 30.0
    positions_batch_size: int = 2000

    api_rate_limit_per_minute: int = 120
    cors_origins: str = "*"

    notifier_poll_seconds: float = 2.0
    notifier_max_attempts: int = 6
    allow_private_webhooks: bool = False
    public_url: str = "http://localhost:8080"

    metrics_port: int = 0


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def get_detection_settings() -> DetectionSettings:
    return DetectionSettings()
