"""Read live AMS Lite slot state from an A1 mini over LAN MQTT."""

from __future__ import annotations

from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv4Network
import json
from math import ceil, isfinite
import os
from pathlib import Path
import re
import ssl
import subprocess
import time
from typing import Any
from uuid import uuid4

import paho.mqtt.client as mqtt

LAN_NETWORKS = tuple(IPv4Network(block) for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
DISCOVER_STUDIO_IP = r"""
$studio = @(Get-Process 'bambu-studio' -ErrorAction SilentlyContinue)
if ($studio.Count -gt 0) {
    Get-NetTCPConnection -State Established -RemotePort 8883 -ErrorAction SilentlyContinue |
        Where-Object { $_.OwningProcess -in $studio.Id } |
        Select-Object -ExpandProperty RemoteAddress -Unique
}
"""


@dataclass(frozen=True)
class Connection:
    ip: str
    serial: str
    access_code: str = field(repr=False)

    def __post_init__(self) -> None:
        if not lan_ipv4(self.ip):
            raise ValueError("--ip にはプリンターのプライベート LAN IPv4 アドレスを指定してください。")
        if not re.fullmatch(r"030[A-Z0-9]+", self.serial):
            raise ValueError("ams は A1 mini（シリアル番号が 030 で始まる機種）に対応しています。")


def lan_ipv4(value: str) -> str | None:
    try:
        ip = IPv4Address(value)
    except ValueError:
        return None
    return str(ip) if any(ip in network for network in LAN_NETWORKS) else None


def studio_connection(ip_override: str | None) -> Connection:
    if os.name != "nt" or not os.environ.get("APPDATA"):
        raise ValueError("--studio は Windows の Bambu Studio に対応しています。")

    conf = Path(os.environ["APPDATA"]) / "BambuStudio/BambuStudio.conf"
    # Bambu Studio appends a checksum to the JSON object.
    settings, _ = json.JSONDecoder().raw_decode(conf.read_text(encoding="utf-8-sig").lstrip())
    serial = settings.get("app", {}).get("user_last_selected_machine")
    if not isinstance(serial, str) or not re.fullmatch(r"030[A-Z0-9]+", serial):
        raise ValueError("Bambu Studio で登録済みの A1 mini を選択してください。")

    for section in ("user_access_code", "access_code"):
        code = settings.get(section, {}).get(serial)
        if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9]{8}", code):
            ip = ip_override if ip_override is not None else studio_lan_ip()
            return Connection(ip, serial, code)
    raise ValueError("選択した A1 mini の LAN アクセスコードが Bambu Studio にありません。")


def studio_lan_ip() -> str:
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", DISCOVER_STUDIO_IP],
            capture_output=True, text=True, timeout=5, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Studio の LAN 接続を確認できません。既知の IP を --ip で指定してください。") from None
    candidates = {ip for line in result.stdout.splitlines() if (ip := lan_ipv4(line.strip()))}
    if len(candidates) == 1:
        return candidates.pop()
    if candidates:
        raise ValueError("Studio の LAN 接続先が複数あります。A1 mini の IP を --ip で指定してください。")
    raise ValueError("Studio に有効な LAN 接続がありません。A1 mini の IP を --ip で指定してください。")


def ams_slots(report: dict[str, Any]) -> list[dict[str, str | bool | None]]:
    ams = report.get("ams", {})
    units = ams.get("ams", [])
    if len(units) != 1 or str(units[0].get("id")) != "0":
        raise ValueError("The full status did not identify a single AMS Lite at unit 0.")
    bits = ams.get("tray_exist_bits")
    if not isinstance(bits, str) or not re.fullmatch(r"[0-9A-Fa-f]+", bits):
        raise ValueError("The full status did not include a valid AMS occupancy bitmap.")

    occupied = int(bits, 16)
    trays = {str(tray.get("id")): tray for tray in (units[0].get("tray") or [])}
    slots = []
    for index in range(4):
        loaded = bool(occupied & (1 << index))
        tray = trays.get(str(index), {}) if loaded else {}
        color = tray.get("tray_color")
        rgb = None
        if isinstance(color, str) and re.fullmatch(r"[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?", color):
            rgb = "#" + color[:6].upper()
        slots.append({
            "slot": f"A{index + 1}",
            "loaded": loaded,
            "material": tray.get("tray_type") or None,
            "label": tray.get("tray_sub_brands") or None,
            "rgb": rgb,
        })
    return slots


def read_ams_status(connection: Connection, ca_file: Path, timeout: float) -> dict[str, Any]:
    if not isfinite(timeout) or timeout <= 0:
        raise ValueError("--timeout には正の有限値を指定してください。")
    serial = connection.serial

    class PrinterClient(mqtt.Client):
        def _ssl_wrap_socket(self, tcp_socket):
            # Match the expected printer serial before sending the MQTT credentials.
            secured = super()._ssl_wrap_socket(tcp_socket)
            cert = secured.getpeercert()
            subject = dict(pair for rdn in cert["subject"] for pair in rdn)
            if subject.get("commonName") != serial:
                secured.close()
                raise ssl.SSLError("Printer certificate does not match the expected A1 mini serial.")
            return secured

    snapshot = None
    failure = None
    phase = "MQTT authentication"

    def on_connect(client, userdata, flags, reason, properties):
        nonlocal failure, phase
        if reason != 0:
            failure = f"MQTT authentication failed ({reason})."
            return
        phase = "report subscription"
        result, _ = client.subscribe(f"device/{serial}/report")
        if result != mqtt.MQTT_ERR_SUCCESS:
            failure = "MQTT could not subscribe to the printer report."

    def on_subscribe(client, userdata, mid, reasons, properties):
        nonlocal failure, phase
        if any(reason.is_failure for reason in reasons):
            failure = "The printer rejected the MQTT report subscription."
            return
        phase = "fresh full report"
        request = {"pushing": {"sequence_id": "0", "command": "pushall"}}
        result = client.publish(f"device/{serial}/request", json.dumps(request))
        if result.rc != mqtt.MQTT_ERR_SUCCESS:
            failure = "MQTT could not send the printer status request."

    def on_message(client, userdata, message):
        nonlocal snapshot
        if message.retain or phase != "fresh full report":
            return
        try:
            packet = json.loads(message.payload)
        except (UnicodeError, ValueError):
            return
        if not isinstance(packet, dict):
            return
        report = packet.get("print")
        if isinstance(report, dict) and report.get("command") == "push_status" and report.get("msg") in (0, "0"):
            snapshot = report

    client = PrinterClient(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id="ams-read-" + uuid4().hex[:10],
        reconnect_on_failure=False,
    )
    context = ssl.create_default_context(cafile=str(ca_file))
    context.check_hostname = False
    client.tls_set_context(context)
    client.tls_insecure_set(True)  # The certificate identity is checked against the serial above.
    client.username_pw_set("bblp", connection.access_code)
    client.connect_timeout = timeout
    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message
    try:
        client.connect(connection.ip, 8883, keepalive=20)
    except ssl.SSLCertVerificationError as exc:
        raise ValueError(f"LAN TLS certificate validation failed ({exc.verify_message}).") from None
    except OSError as exc:
        raise ValueError(f"LAN TCP/TLS connection failed ({exc}).") from None

    deadline = time.monotonic() + timeout
    try:
        for _ in range(ceil(timeout) * 4 + 128):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or failure or snapshot is not None:
                break
            result = client.loop(timeout=min(0.25, remaining))
            if result != mqtt.MQTT_ERR_SUCCESS and not failure:
                failure = f"MQTT connection ended during {phase} ({mqtt.error_string(result)})."
    finally:
        client.disconnect()

    if failure:
        raise ValueError(failure)
    if snapshot is None:
        raise ValueError(f"No response during {phase} within {timeout:g} seconds.")
    return snapshot
