"""API v1: strict payloads and explicit results of each observation."""

import ipaddress
import re
import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StrictBool,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.kernel.models import ProbeStatus, TestOutcome

API_V1_PREFIX = "/api/v1"
CameraProfile = Literal["rtsp", "bcs", "hikvision", "onvif"]
RTSP_PROFILE_PATHS = {
    "bcs": "/cam/realmonitor?channel=1&subtype=0",
    "hikvision": "/Streaming/Channels/101",
}


def require_aware_utc(value):
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must include a UTC offset")
    return value.astimezone(UTC)


def valid_ip(value):
    try:
        return str(ipaddress.ip_address(value)) if value is not None else None
    except ValueError as exc:
        raise ValueError("Nieprawidłowy adres IP") from exc


def valid_rtsp_path(value):
    if value is None:
        return None
    if not value.startswith("/") or any(ord(c) < 33 for c in value) or "#" in value:
        raise ValueError("Ścieżka RTSP musi zaczynać się / i nie może zawierać białych znaków")
    return value


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, allow_inf_nan=False)


class LoginRequest(ApiModel):
    username: str = Field(min_length=1, max_length=100)
    password: SecretStr


class OrganizationInput(ApiModel):
    name: str = Field(min_length=1, max_length=200)
    contact_email: str | None = Field(default=None, max_length=200)
    contact_phone: str | None = Field(default=None, max_length=50)
    sla_uptime_target: float = Field(default=99.5, ge=0, le=100)


class LocationInput(ApiModel):
    organization_id: uuid.UUID
    name: str = Field(min_length=1, max_length=200)
    address: str | None = Field(default=None, max_length=300)
    timezone_name: str = "Europe/Warsaw"
    # Etap 10: set on the probe (Testy); an older panel may still send it here.
    scan_interval_s: int | None = Field(default=None, ge=30, le=86400)
    # None: the default for a new location, no change for an existing one (older panel tab).
    quick_interval_s: int | None = Field(default=None, ge=0, le=300)

    @field_validator("quick_interval_s")
    @classmethod
    def quick_off_or_sensible(cls, value):
        if value is not None and 0 < value < 5:
            raise ValueError("Szybkie sprawdzanie: 0 (wyłączone) albo od 5 do 300 sekund")
        return value

    @field_validator("timezone_name")
    @classmethod
    def timezone_exists(cls, value):
        value = value.strip()  # Windows accepts a trailing space, browsers do not.
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Nieprawidłowa strefa IANA") from exc
        return value


class CameraConnection(ApiModel):
    ip_address: str
    rtsp_port: int = Field(default=554, ge=1, le=65535)
    rtsp_path: str = Field(default="/", min_length=1, max_length=300)
    camera_profile: CameraProfile = "rtsp"
    onvif_port: int = Field(default=80, ge=1, le=65535)
    onvif_tls: StrictBool = False
    username: str | None = Field(default=None, max_length=100)
    password: SecretStr | None = None
    _ip = field_validator("ip_address")(valid_ip)
    _path = field_validator("rtsp_path")(valid_rtsp_path)

    @model_validator(mode="after")
    def apply_profile_path(self):
        if "rtsp_path" not in self.model_fields_set and self.camera_profile in RTSP_PROFILE_PATHS:
            self.rtsp_path = RTSP_PROFILE_PATHS[self.camera_profile]
        return self


class DeviceInput(CameraConnection):
    location_id: uuid.UUID
    name: str = Field(min_length=1, max_length=200)
    is_active: StrictBool = True
    model: str | None = Field(default=None, max_length=100)
    serial_number: str | None = Field(default=None, max_length=150)
    service_notes: str | None = Field(default=None, max_length=4000)
    scan_interval_s: int | None = Field(default=None, ge=30, le=86400)


class ProbeInput(ApiModel):
    name: str = Field(min_length=1, max_length=100)
    location_id: uuid.UUID | None = None


class ProbeAssignment(ApiModel):
    location_id: uuid.UUID | None


class ProbeLocations(ApiModel):
    location_ids: list[uuid.UUID] = Field(max_length=50)


class MaintenanceInput(ApiModel):
    starts_at: datetime
    ends_at: datetime
    reason: str = Field(min_length=1, max_length=300)
    _utc = field_validator("starts_at", "ends_at")(require_aware_utc)

    @model_validator(mode="after")
    def period(self):
        if self.ends_at <= self.starts_at:
            raise ValueError("Koniec musi być później niż początek")
        return self


class ProbeRegistrationRequest(ApiModel):
    instance_id: uuid.UUID
    hardware_fingerprint: str = Field(min_length=16, max_length=128)
    mac_addresses: list[str] = Field(min_length=1, max_length=8)
    lan_ip: str | None = None
    software_version: str = Field(min_length=1, max_length=32)
    _ip = field_validator("lan_ip")(valid_ip)

    @field_validator("mac_addresses")
    @classmethod
    def normalize_macs(cls, values):
        result = []
        for value in values:
            value = value.strip().lower().replace("-", ":")
            if not re.fullmatch(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}", value):
                raise ValueError("Nieprawidłowy adres MAC")
            if value not in result:
                result.append(value)
        return result


class ProbeRegistrationResponse(ApiModel):
    probe_id: uuid.UUID
    status: ProbeStatus
    location_id: uuid.UUID | None
    server_time: datetime
    config_version: int


class ProbeHealth(ApiModel):
    clock_ok: bool | None = None
    queue_rejected: int = Field(default=0, ge=0)
    queue_full: bool = False
    cycle_overdue: bool = False
    cycle_duration_s: float | None = Field(default=None, ge=0)
    cpu_percent: float | None = Field(default=None, ge=0, le=100)
    ram_percent: float | None = Field(default=None, ge=0, le=100)
    cpu_temp_c: float | None = None
    disk_free_mb: int | None = Field(default=None, ge=0)
    active_camera_tests: int = Field(default=0, ge=0)
    queue_pending: int = Field(default=0, ge=0)


class LinkReport(ApiModel):
    """What the probe measured about its own link. Optional: older probes send nothing."""

    protocol: int = Field(default=1, ge=1, le=99)
    capabilities: list[Annotated[str, StringConstraints(pattern=r"^[a-z0-9_.]{1,40}$")]] = Field(
        default_factory=list, max_length=16
    )
    rtt_ms: float | None = Field(default=None, ge=0, le=600_000)
    clock_offset_ms: float | None = Field(default=None, ge=-86_400_000, le=86_400_000)
    # How often this probe promises a heartbeat; lets the central notice silence sooner.
    heartbeat_s: int | None = Field(default=None, ge=10, le=300)

    @field_validator("clock_offset_ms", mode="before")
    @classmethod
    def ignore_absurd_offset(cls, value):
        """A probe that booted with a wrong clock must still be able to report (agent 0.6.2)."""
        if isinstance(value, int | float) and not -86_400_000 <= value <= 86_400_000:
            return None
        return value


class UsageRow(ApiModel):
    """Running total of one day; sending it again changes nothing."""

    day: date
    category: Literal["monitoring", "preview", "network"]
    sent: int = Field(ge=0, le=2**53)
    received: int = Field(ge=0, le=2**53)


Moment = Annotated[str, StringConstraints(max_length=40, pattern=r"^[0-9T:+.Z-]{10,40}$")]


class NetwatchAction(ApiModel):
    step: Literal["reconnect", "restart_network", "reboot"]
    at: Moment


class NetwatchReport(ApiModel):
    """The probe's network watchdog as the probe saw it. Words and times only."""

    phase: Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,30}$")] | None = None
    written_at: Moment | None = None
    lost_since: Moment | None = None
    last_action: NetwatchAction | None = None
    actions: list[NetwatchAction] = Field(default_factory=list, max_length=10)


LoadPart = Literal[
    "tests",
    "watch",
    "live",
    "thumbs",
    "on_demand",
    "recorders",
    "central",
    "screen",
    "program",
    "system",
]


class LoadSample(ApiModel):
    """What the probe used over a few minutes and how many cameras it watched then."""

    started_at: datetime
    period_s: int = Field(ge=30, le=3600)
    cpu_avg: float = Field(ge=0, le=100)
    cpu_max: float = Field(ge=0, le=100)
    cores: int = Field(ge=1, le=1024)
    ram_used_mb: int = Field(ge=0, le=2**31 - 1)
    ram_total_mb: int = Field(ge=1, le=2**31 - 1)
    own_ram_mb: int = Field(ge=0, le=2**31 - 1)
    temp_max_c: float | None = Field(default=None, ge=-60, le=150)
    guarded: int = Field(ge=0, le=100_000)
    patrolled: int = Field(ge=0, le=100_000)
    frames: int = Field(ge=0, le=2**31 - 1)
    frame_ms: float | None = Field(default=None, ge=0, le=600_000)
    lan_rx_kbps: float | None = Field(default=None, ge=0, le=100_000_000)
    stream_drops: int = Field(ge=0, le=2**31 - 1)
    # probe 1.9.0, read from central 1.19.0 on (an older central refuses them)
    parts: dict[LoadPart, float] | None = Field(default=None, max_length=12)
    ram_parts_mb: dict[LoadPart, int] | None = Field(default=None, max_length=12)
    lan_tx_kbps: float | None = Field(default=None, ge=0, le=100_000_000)
    live_streams: int | None = Field(default=None, ge=0, le=1000)
    _utc = field_validator("started_at")(require_aware_utc)

    @field_validator("parts")
    @classmethod
    def share(cls, value):
        if value and any(not 0 <= x <= 100 for x in value.values()):
            raise ValueError("Udział spoza 0-100%")
        return value

    @field_validator("ram_parts_mb")
    @classmethod
    def megabytes(cls, value):
        if value and any(not 0 <= x <= 2**31 - 1 for x in value.values()):
            raise ValueError("Nieprawidłowa pamięć")
        return value


class LiveLoad(ApiModel):
    """One reading every 2 s while somebody watches the probe's load (probe 1.9.0)."""

    at: datetime
    cpu: float = Field(ge=0, le=100)
    parts: dict[LoadPart, float] = Field(max_length=12)
    ram_pct: float = Field(ge=0, le=100)
    ram_used_mb: int = Field(ge=0, le=2**31 - 1)
    ram_total_mb: int = Field(ge=1, le=2**31 - 1)
    ram_parts_mb: dict[LoadPart, int] = Field(default_factory=dict, max_length=12)
    temp_c: float | None = Field(default=None, ge=-60, le=150)
    rx_kbps: float = Field(ge=0, le=100_000_000)
    tx_kbps: float = Field(ge=0, le=100_000_000)
    live_streams: int = Field(ge=0, le=1000)
    _utc = field_validator("at")(require_aware_utc)
    _share = field_validator("parts")(LoadSample.share.__func__)
    _megabytes = field_validator("ram_parts_mb")(LoadSample.megabytes.__func__)


class HeartbeatRequest(ApiModel):
    instance_id: uuid.UUID
    boot_id: str = Field(min_length=1, max_length=128)
    sent_at: datetime
    lan_ip: str | None = None
    software_version: str = Field(min_length=1, max_length=32)
    health: ProbeHealth
    link: LinkReport | None = None
    usage: list[UsageRow] = Field(default_factory=list, max_length=100)
    netwatch: NetwatchReport | None = None
    load: list[LoadSample] = Field(default_factory=list, max_length=24)
    _utc = field_validator("sent_at")(require_aware_utc)
    _ip = field_validator("lan_ip")(valid_ip)


class CommandInput(ApiModel):
    command: Literal["run_tests"]


class CommandAck(ApiModel):
    status: Literal["completed", "failed"]
    detail: str = Field(default="", max_length=300)


class DeviceTask(ApiModel):
    id: uuid.UUID
    name: str = ""
    location: str = ""
    quick: bool = True  # this location wants quick checks; agents before 1.3.0 do not know it
    ip_address: str
    rtsp_port: int
    rtsp_path: str
    camera_profile: CameraProfile = "rtsp"
    onvif_port: int = 80
    onvif_tls: bool = False
    username: str | None
    password: str | None = Field(repr=False)
    auth_suspended: bool
    credential_version: int
    policy_id: uuid.UUID
    policy_starts_at: datetime
    interval_s: int
    maintenance: list[dict[str, Any]]
    image_mode: Literal["off", "patrol", "guard"] = "off"
    image_learn_from: datetime | None = None
    # Etap 10 (probe 1.10.0): which parts of a camera test run, how often the picture is seen.
    checks: dict[str, bool] | None = None
    picture_every_s: int | None = None


class ImageReport(ApiModel):
    """Numbers the probe read from the camera's picture, and what it made of them."""

    brightness: float | None = Field(default=None, ge=0, le=255)
    contrast: float | None = Field(default=None, ge=0, le=255)
    sharpness: float | None = Field(default=None, ge=0, le=1e9)
    change: float | None = Field(default=None, ge=0, le=255)
    night: StrictBool | None = None
    state: Literal["learning", "ok", "covered", "moved", "frozen"]
    since: datetime | None = None
    watched_since: datetime | None = None  # the probe's memory of the picture begins here

    @field_validator("since", "watched_since")
    @classmethod
    def moments_utc(cls, value):
        return require_aware_utc(value) if value is not None else None


class TestResultItem(ApiModel):
    result_id: uuid.UUID
    cycle_id: uuid.UUID
    device_id: uuid.UUID
    tested_at: datetime
    scheduled_at: datetime | None = None
    policy_id: uuid.UUID | None = None
    credential_version: int = Field(default=1, ge=1)
    ping_ok: StrictBool | None = None
    tcp_rtsp_ok: StrictBool | None = None
    auth_ok: StrictBool | None = None
    frame_ok: StrictBool | None = None
    latency_ms: float | None = Field(default=None, ge=0)
    outcome: TestOutcome
    # Only a code is stored; raw RTSP/FFmpeg errors can contain credentials.
    detail: str | None = Field(default=None, max_length=2000)
    image: ImageReport | None = None  # probes from 1.7.0, only with a picture
    _utc = field_validator("tested_at")(require_aware_utc)

    @field_validator("scheduled_at")
    @classmethod
    def scheduled_utc(cls, value):
        return require_aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def evidence(self):
        if (self.scheduled_at is None) != (self.policy_id is None):
            raise ValueError("scheduled_at i policy_id muszą wystąpić razem")
        if self.auth_ok is False and self.outcome != TestOutcome.AUTH_ERROR:
            raise ValueError("Nieudana autoryzacja wymaga auth_error")
        if self.outcome == TestOutcome.UNKNOWN and (
            self.auth_ok is not None or self.frame_ok is not None
        ):
            raise ValueError("unknown nie może zawierać zakończonej diagnozy RTSP")
        if self.frame_ok is True and self.outcome != TestOutcome.ONLINE:
            raise ValueError("Poprawna klatka wymaga wyniku online")
        if self.image is not None and self.outcome != TestOutcome.ONLINE:
            raise ValueError("Liczby obrazu tylko przy wyniku online")
        if self.outcome == TestOutcome.ONLINE and (
            self.frame_ok is not True or self.auth_ok is not True
        ):
            raise ValueError("online requires frame_ok=true and auth_ok=true")
        if self.outcome == TestOutcome.AUTH_ERROR and (
            self.auth_ok is not False or self.frame_ok is not None
        ):
            raise ValueError("auth_error wymaga auth_ok=false i pominięcia pobierania klatki")
        if self.outcome == TestOutcome.OFFLINE and (
            self.ping_ok is not False
            or self.tcp_rtsp_ok is not False
            or self.auth_ok is not None
            or self.frame_ok is not None
        ):
            raise ValueError("offline wymaga dwóch błędów sieci i pominięcia RTSP")
        if self.outcome == TestOutcome.STREAM_ERROR and (
            self.auth_ok is not True or self.frame_ok is not False
        ):
            raise ValueError("stream_error wymaga auth_ok=true, frame_ok=false")
        if self.outcome in (TestOutcome.SKIPPED_AUTH_FROZEN, TestOutcome.SKIPPED_MAINTENANCE):
            if any(
                x is not None for x in (self.ping_ok, self.tcp_rtsp_ok, self.auth_ok, self.frame_ok)
            ):
                raise ValueError("Pominięty test nie zawiera pomiarów")
        return self


class TestResultBatchRequest(ApiModel):
    batch_id: uuid.UUID
    instance_id: uuid.UUID
    results: list[TestResultItem] = Field(min_length=1, max_length=200)
    sent_at: datetime | None = None

    @field_validator("sent_at")
    @classmethod
    def sent_utc(cls, value):
        return require_aware_utc(value) if value is not None else None

    @model_validator(mode="after")
    def unique_ids(self):
        ids = [r.result_id for r in self.results]
        if len(ids) != len(set(ids)):
            raise ValueError("result_id values must be unique within a batch")
        return self


class ResultDecision(ApiModel):
    result_id: uuid.UUID
    status: Literal["accepted", "duplicate", "rejected"]
    reason: str | None = None


class TestResultBatchResponse(ApiModel):
    batch_id: uuid.UUID
    decisions: list[ResultDecision]
