"""
IT-BLUE CCTV — Modele bazy danych (SQLAlchemy 2.0)
Schemat zgodny z Dokumentacją Założeń v2.1

Hierarchia: Organizacja -> Lokalizacja -> Sonda -> Urządzenie -> Logi
Wymagania: pip install sqlalchemy psycopg2-binary alembic
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


# ============================================================
# Enumy statusów (zgodne z dokumentacją v2.1)
# ============================================================

class ProbeStatus(enum.Enum):
    UNASSIGNED = "unassigned"   # sonda po pierwszym handshake, czeka na przypisanie
    ONLINE = "online"           # heartbeat w ostatnich ~2 minutach
    OFFLINE = "offline"         # brak heartbeatu — awaria łącza lub sprzętu
    CONFLICT = "conflict"       # ten sam token z dwóch MAC — zablokowana, ręczna weryfikacja


class DeviceStatus(enum.Enum):
    UNKNOWN = "unknown"             # jeszcze nie testowane
    ONLINE = "online"               # pełna kaskada zaliczona
    OFFLINE = "offline"             # ping i TCP 554 nie odpowiadają
    AUTH_ERROR = "auth_error"       # potwierdzone 401 x2 — kamera zamrożona (Anti-Lockout)
    STREAM_ERROR = "stream_error"   # autoryzacja OK, brak klatki — problem sprzętowy


class CommandType(enum.Enum):
    RUN_TESTS = "run_tests"     # wymuszenie natychmiastowego cyklu diagnostycznego
    REBOOT = "reboot"           # restart systemowy sondy
    OTA_UPDATE = "ota_update"   # aktualizacja oprogramowania (etap 6 planu)


class CommandStatus(enum.Enum):
    PENDING = "pending"         # czeka na odbiór przy najbliższym heartbeacie
    DELIVERED = "delivered"     # sonda potwierdziła odbiór
    COMPLETED = "completed"     # sonda zaraportowała wykonanie
    FAILED = "failed"


# ============================================================
# Modele
# ============================================================

class Organization(Base):
    """Klient (firma), z którą podpisana jest umowa SLA."""
    __tablename__ = "organizations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    contact_email: Mapped[str | None] = mapped_column(String(200))
    contact_phone: Mapped[str | None] = mapped_column(String(50))
    # Próg SLA do raportów miesięcznych, np. 99.5 (%)
    sla_uptime_target: Mapped[float | None] = mapped_column(Float)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    locations: Mapped[list["Location"]] = relationship(
        back_populates="organization", cascade="all, delete-orphan"
    )


class Location(Base):
    """Fizyczna lokalizacja klienta (biuro, magazyn, sklep)."""
    __tablename__ = "locations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    address: Mapped[str | None] = mapped_column(String(300))
    # Interwał pełnego cyklu diagnostycznego w sekundach (domyślnie 5 min)
    scan_interval_s: Mapped[int] = mapped_column(Integer, default=300)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    organization: Mapped["Organization"] = relationship(back_populates="locations")
    probes: Mapped[list["Probe"]] = relationship(back_populates="location")
    devices: Mapped[list["Device"]] = relationship(
        back_populates="location", cascade="all, delete-orphan"
    )


class Probe(Base):
    """Fizyczna sonda (RPi / Thin Client) w sieci klienta."""
    __tablename__ = "probes"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    # NULL = sonda "na biurku", jeszcze nieprzypisana do klienta
    location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("locations.id", ondelete="SET NULL"), nullable=True
    )
    # Przechowujemy HASH tokena (SHA-256), nie sam token — patrz uwaga na dole pliku
    auth_token_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, index=True
    )
    token_revoked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    mac_address: Mapped[str | None] = mapped_column(String(17))
    lan_ip: Mapped[str | None] = mapped_column(String(45))   # 45 = mieści IPv6
    wan_ip: Mapped[str | None] = mapped_column(String(45))
    software_version: Mapped[str | None] = mapped_column(String(20))

    # Telemetria z ostatniego heartbeatu:
    # {"cpu_percent": 12, "ram_percent": 45, "cpu_temp": 55.2,
    #  "disk_free_mb": 8100, "active_camera_tests": 2}
    system_health: Mapped[dict | None] = mapped_column(JSONB)

    status: Mapped[ProbeStatus] = mapped_column(
        Enum(ProbeStatus), default=ProbeStatus.UNASSIGNED, nullable=False
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    location: Mapped["Location"] = relationship(back_populates="probes")
    commands: Mapped[list["ProbeCommand"]] = relationship(
        back_populates="probe", cascade="all, delete-orphan"
    )


class Device(Base):
    """Urządzenie testowane przez sondę (kamera IP, rejestrator NVR)."""
    __tablename__ = "devices"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("locations.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)  # np. "Kamera - wjazd"
    ip_address: Mapped[str] = mapped_column(String(45), nullable=False)
    rtsp_port: Mapped[int] = mapped_column(Integer, default=554)
    rtsp_path: Mapped[str] = mapped_column(String(300), default="/")
    username: Mapped[str | None] = mapped_column(String(100))
    # Hasło zaszyfrowane Fernet (AES-128) — NIGDY czystym tekstem.
    # Szyfrowanie/deszyfrowanie wyłącznie w warstwie serwisowej aplikacji.
    password_encrypted: Mapped[str | None] = mapped_column(Text)

    # Metadane serwisowe (przydatne do raportów i gwarancji)
    model: Mapped[str | None] = mapped_column(String(100))
    serial_number: Mapped[str | None] = mapped_column(String(100))

    status: Mapped[DeviceStatus] = mapped_column(
        Enum(DeviceStatus), default=DeviceStatus.UNKNOWN, nullable=False
    )
    # Anti-Lockout: stan zamrożenia trzymany centralnie, nie tylko w RAM sondy —
    # dzięki temu restart sondy nie kasuje zamrożenia i kamera nie dostaje bana
    frozen_until: Mapped[datetime | None] = mapped_column(DateTime)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)  # wyłączenie z testów bez usuwania
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    location: Mapped["Location"] = relationship(back_populates="devices")
    logs: Mapped[list["TestLog"]] = relationship(
        back_populates="device", cascade="all, delete-orphan"
    )


class TestLog(Base):
    """
    Surowy wynik pojedynczego testu urządzenia (co 5 min).
    Retencja: 7 dni, potem agregacja do DailyStat i usunięcie (skrypt retencji).
    """
    __tablename__ = "test_logs"

    # BIGINT autoincrement zamiast UUID — tabela masowa, liczy się rozmiar indeksu
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    device_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"), nullable=False
    )
    probe_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("probes.id", ondelete="SET NULL")
    )
    tested_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    ping_ok: Mapped[bool | None] = mapped_column(Boolean)
    tcp_554_ok: Mapped[bool | None] = mapped_column(Boolean)   # fallback TCP
    auth_ok: Mapped[bool | None] = mapped_column(Boolean)      # test DESCRIBE
    frame_ok: Mapped[bool | None] = mapped_column(Boolean)     # pobranie klatki
    latency_ms: Mapped[float | None] = mapped_column(Float)    # opóźnienie pinga

    result_status: Mapped[DeviceStatus] = mapped_column(Enum(DeviceStatus), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text)  # surowy komunikat błędu do debugowania

    device: Mapped["Device"] = relationship(back_populates="logs")

    __table_args__ = (
        # Kluczowy indeks pod zapytania panelu ("logi kamery X z ostatnich 24h")
        # i pod skrypt retencji ("wszystko starsze niż 7 dni")
        Index("ix_test_logs_device_time", "device_id", "tested_at"),
        Index("ix_test_logs_tested_at", "tested_at"),
    )


class DailyStat(Base):
    """
    Zagregowane statystyki dzienne per urządzenie — trwały zapis do raportów SLA.
    Tworzone przez skrypt retencji z surowych TestLog przed ich usunięciem.
    """
    __tablename__ = "daily_stats"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    device_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"), nullable=False
    )
    date: Mapped[datetime] = mapped_column(DateTime, nullable=False)  # dzień (00:00)

    total_tests: Mapped[int] = mapped_column(Integer, default=0)
    successful_tests: Mapped[int] = mapped_column(Integer, default=0)
    uptime_percent: Mapped[float | None] = mapped_column(Float)   # np. 99.8
    avg_latency_ms: Mapped[float | None] = mapped_column(Float)
    # Liczniki błędów per typ — do raportu widać, CO się działo, nie tylko ile
    count_offline: Mapped[int] = mapped_column(Integer, default=0)
    count_auth_error: Mapped[int] = mapped_column(Integer, default=0)
    count_stream_error: Mapped[int] = mapped_column(Integer, default=0)

    __table_args__ = (
        Index("ix_daily_stats_device_date", "device_id", "date", unique=True),
    )


class ProbeCommand(Base):
    """
    Kolejka komend administracyjnych dla sond (RUN_TESTS, REBOOT, OTA_UPDATE).
    Sonda odbiera PENDING przy heartbeacie, raportuje wykonanie.
    """
    __tablename__ = "probe_commands"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    probe_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("probes.id", ondelete="CASCADE"), nullable=False
    )
    command: Mapped[CommandType] = mapped_column(Enum(CommandType), nullable=False)
    # Dane dodatkowe komendy, np. dla OTA: {"version": "1.2.0", "url": "...", "signature": "..."}
    payload: Mapped[dict | None] = mapped_column(JSONB)

    status: Mapped[CommandStatus] = mapped_column(
        Enum(CommandStatus), default=CommandStatus.PENDING, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)
    result_detail: Mapped[str | None] = mapped_column(Text)

    probe: Mapped["Probe"] = relationship(back_populates="commands")

    __table_args__ = (
        Index("ix_probe_commands_pending", "probe_id", "status"),
    )


# ============================================================
# UWAGI PROJEKTOWE
# ============================================================
# 1. auth_token_hash zamiast auth_token:
#    W bazie trzymamy SHA-256 tokena, nie sam token (analogia do haseł).
#    Wyciek dumpa bazy nie ujawnia wtedy działających tokenów sond.
#    Token w czystej postaci istnieje tylko: (a) na karcie SD sondy,
#    (b) jednorazowo na ekranie panelu przy generowaniu.
#
# 2. frozen_until w tabeli devices (nie tylko w RAM sondy):
#    Restart sondy nie może kasować zamrożenia Anti-Lockout — inaczej
#    po każdym reboocie kamera ze złym hasłem znów dostaje 2 próby.
#    Sonda otrzymuje flagę zamrożenia razem z listą zadań z /tasks.
#
# 3. TestLog.id jako BIGINT (Integer z autoincrement w PG = SERIAL/BIGSERIAL):
#    Przy docelowo milionach wierszy UUID jako PK niepotrzebnie
#    powiększa indeksy. W migracji Alembic warto jawnie użyć BigInteger.
#
# 4. Skrypt retencji (osobne zadanie, np. cron/APScheduler na serwerze):
#    - agreguje TestLog starsze niż 7 dni do DailyStat,
#    - usuwa zagregowane surowe wpisy,
#    - loguje własne działanie (ile usunięto/zagregowano).
