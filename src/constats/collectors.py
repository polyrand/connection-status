"""Async collector functions for network metrics."""

import asyncio
import re
import socket
from dataclasses import dataclass
from enum import StrEnum

import psutil


class InternetProvider(StrEnum):
    """Internet connectivity check providers."""

    CLOUDFLARE = "cloudflare"
    GOOGLE = "google"
    GSTATIC = "gstatic"
    MICROSOFT = "microsoft"
    UBUNTU = "ubuntu"
    OPENDNS = "opendns"
    QUAD9 = "quad9"


@dataclass(slots=True, frozen=True)
class ProviderInfo:
    """Information about a connectivity provider."""

    name: str
    ping_target: str
    captive_portal_url: str | None = None


PROVIDERS: dict[InternetProvider, ProviderInfo] = {
    InternetProvider.CLOUDFLARE: ProviderInfo(
        name="Cloudflare",
        ping_target="1.1.1.1",
        captive_portal_url="http://cp.cloudflare.com/generate_204",
    ),
    InternetProvider.GOOGLE: ProviderInfo(
        name="Google",
        ping_target="8.8.8.8",
        captive_portal_url="https://google.com/generate_204",
    ),
    InternetProvider.GSTATIC: ProviderInfo(
        name="GStatic",
        ping_target="www.gstatic.com",
        captive_portal_url="http://www.gstatic.com/generate_204",
    ),
    InternetProvider.MICROSOFT: ProviderInfo(
        name="Microsoft",
        ping_target="13.107.4.52",
        captive_portal_url="http://edge-http.microsoft.com/captiveportal/generate_204",
    ),
    InternetProvider.UBUNTU: ProviderInfo(
        name="Ubuntu",
        ping_target="connectivity-check.ubuntu.com",
        captive_portal_url="http://connectivity-check.ubuntu.com",
    ),
    InternetProvider.OPENDNS: ProviderInfo(
        name="OpenDNS",
        ping_target="208.67.222.222",
        captive_portal_url=None,
    ),
    InternetProvider.QUAD9: ProviderInfo(
        name="Quad9",
        ping_target="9.9.9.9",
        captive_portal_url=None,
    ),
}

DEFAULT_PROVIDER = InternetProvider.CLOUDFLARE


def get_provider_info(provider: InternetProvider | str) -> ProviderInfo:
    """Get provider info by name or enum."""
    if isinstance(provider, str):
        provider = InternetProvider(provider)
    return PROVIDERS[provider]


async def get_gateway() -> str | None:
    """Get the default gateway IP address (macOS)."""
    proc = await asyncio.create_subprocess_exec(
        "route",
        "-n",
        "get",
        "default",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await proc.communicate()

    for line in stdout.decode().splitlines():
        if "gateway:" in line:
            return line.split("gateway:")[-1].strip()

    return None


async def get_dns_server() -> str | None:
    """Get the primary DNS server (macOS)."""
    proc = await asyncio.create_subprocess_exec(
        "scutil",
        "--dns",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await proc.communicate()

    for line in stdout.decode().splitlines():
        if "nameserver[0]" in line:
            parts = line.split(":")
            if len(parts) >= 2:
                return parts[-1].strip()

    return None


async def get_wifi_info() -> tuple[str | None, str | None]:
    """Get WiFi network name and frequency band (macOS)."""
    # Try networksetup first (more reliable)
    ssid = await _get_wifi_ssid_networksetup()

    # Try to get band from system_profiler if we have SSID
    band = None
    if ssid:
        band = await _get_wifi_band()

    return ssid, band


async def _get_wifi_ssid_networksetup() -> str | None:
    """Get WiFi SSID using networksetup command."""
    proc = await asyncio.create_subprocess_exec(
        "networksetup",
        "-getairportnetwork",
        "en0",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await proc.communicate()

    output = stdout.decode().strip()
    # Output format: "Current Wi-Fi Network: NetworkName"
    if ":" in output and "not associated" not in output.lower():
        return output.split(":", 1)[-1].strip()

    return None


@dataclass(slots=True, frozen=True)
class WifiDetails:
    """Detailed WiFi connection information."""

    ip_address: str | None
    channel: str | None
    rssi: int | None  # Signal strength in dBm
    noise: int | None  # Noise floor in dBm
    tx_rate: int | None  # TX rate in Mbps
    phy_mode: str | None  # e.g., "802.11ac"
    mcs_index: int | None
    band: str | None  # e.g., "5 GHz"


async def get_wifi_details() -> WifiDetails:
    """Get detailed WiFi connection information (macOS)."""
    async with asyncio.TaskGroup() as tg:
        ip_task = tg.create_task(_get_interface_ip(interface="en0"))
        profiler_task = tg.create_task(_get_system_profiler_wifi())

    ip_address = ip_task.result()
    profiler_data = profiler_task.result()

    channel = profiler_data.get("channel")
    rssi = profiler_data.get("rssi")
    noise = profiler_data.get("noise")
    tx_rate = profiler_data.get("tx_rate")
    phy_mode = profiler_data.get("phy_mode")
    mcs_index = profiler_data.get("mcs_index")
    band = profiler_data.get("band")

    return WifiDetails(
        ip_address=ip_address,
        channel=str(channel) if channel is not None else None,
        rssi=int(rssi) if isinstance(rssi, int) else None,
        noise=int(noise) if isinstance(noise, int) else None,
        tx_rate=int(tx_rate) if isinstance(tx_rate, int) else None,
        phy_mode=str(phy_mode) if phy_mode is not None else None,
        mcs_index=int(mcs_index) if isinstance(mcs_index, int) else None,
        band=str(band) if band is not None else None,
    )


async def _get_interface_ip(interface: str) -> str | None:
    """Get IP address for a network interface."""
    proc = await asyncio.create_subprocess_exec(
        "ipconfig",
        "getifaddr",
        interface,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await proc.communicate()

    if proc.returncode == 0:
        return stdout.decode().strip() or None
    return None


async def _get_system_profiler_wifi() -> dict[str, str | int | None]:
    """Get WiFi details from system_profiler."""
    proc = await asyncio.create_subprocess_exec(
        "system_profiler",
        "SPAirPortDataType",
        "-json",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await proc.communicate()

    result: dict[str, str | int | None] = {}

    try:
        import json

        data = json.loads(stdout.decode())
        airport_data = data.get("SPAirPortDataType", [])
        if not airport_data:
            return result

        interfaces = airport_data[0].get("spairport_airport_interfaces", [])
        for iface in interfaces:
            current_network = iface.get("spairport_current_network_information", {})
            if not current_network:
                continue

            # Channel (e.g., "100 (5GHz, 80MHz)")
            channel_raw = current_network.get("spairport_network_channel", "")
            if channel_raw:
                result["channel"] = channel_raw

                # Extract band from channel
                ch_match = re.search(r"(\d+)", str(channel_raw))
                if ch_match:
                    ch_num = int(ch_match.group(1))
                    if ch_num <= 14:
                        result["band"] = "2.4 GHz"
                    elif ch_num <= 177:
                        result["band"] = "5 GHz"
                    else:
                        result["band"] = "6 GHz"

            # Signal/Noise (e.g., "-52 dBm / -93 dBm")
            signal_noise = current_network.get("spairport_signal_noise", "")
            if signal_noise:
                sn_match = re.search(r"(-?\d+)\s*dBm\s*/\s*(-?\d+)\s*dBm", signal_noise)
                if sn_match:
                    result["rssi"] = int(sn_match.group(1))
                    result["noise"] = int(sn_match.group(2))

            # TX Rate (Mbps)
            tx_rate = current_network.get("spairport_network_rate")
            if tx_rate is not None:
                result["tx_rate"] = int(tx_rate)

            # PHY Mode
            phy_mode = current_network.get("spairport_network_phymode")
            if phy_mode:
                result["phy_mode"] = phy_mode

            # MCS Index
            mcs_index = current_network.get("spairport_network_mcs")
            if mcs_index is not None:
                result["mcs_index"] = int(mcs_index)

            break  # Only need first interface with current network info

    except Exception:
        pass

    return result


async def _get_wifi_band() -> str | None:
    """Get WiFi band using system_profiler (slower but more reliable)."""
    details = await _get_system_profiler_wifi()
    return details.get("band")  # type: ignore[return-value]


async def ping_once(target: str, timeout: float = 2.0) -> float | None:
    """Ping a target once and return latency in ms, or None on failure."""
    # On macOS, -W is timeout in milliseconds
    timeout_ms = int(timeout * 1000)
    try:
        proc = await asyncio.create_subprocess_exec(
            "ping",
            "-c",
            "1",
            "-W",
            str(timeout_ms),
            target,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await proc.communicate()

        if proc.returncode != 0:
            return None

        match = re.search(r"time=(\d+\.?\d*)", stdout.decode())
        if match:
            return float(match.group(1))
    except (OSError, FileNotFoundError):
        pass

    return None


@dataclass(slots=True, frozen=True)
class CaptivePortalResult:
    """Result of a captive portal check."""

    is_online: bool
    http_code: int | None
    dns_time_ms: float | None
    connect_time_ms: float | None
    total_time_ms: float | None


async def check_captive_portal(
    url: str,
    timeout: float = 10.0,
) -> CaptivePortalResult:
    """Check internet connectivity using a captive portal URL.

    Returns detailed timing metrics similar to the check-online script.
    """
    proc = await asyncio.create_subprocess_exec(
        "curl",
        "--silent",
        "--output",
        "/dev/null",
        "--max-time",
        str(timeout),
        "--write-out",
        "http_code=%{http_code} time_namelookup=%{time_namelookup} time_connect=%{time_connect} time_total=%{time_total}",
        url,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await proc.communicate()

    if proc.returncode != 0:
        return CaptivePortalResult(
            is_online=False,
            http_code=None,
            dns_time_ms=None,
            connect_time_ms=None,
            total_time_ms=None,
        )

    try:
        output = stdout.decode().strip()
        metrics: dict[str, str] = {}
        for part in output.split(" "):
            if "=" in part:
                key, value = part.split("=", 1)
                metrics[key] = value

        http_code = int(metrics.get("http_code", "0"))
        is_online = http_code == 204

        dns_time_ms = float(metrics.get("time_namelookup", "0")) * 1000
        connect_time_ms = float(metrics.get("time_connect", "0")) * 1000
        total_time_ms = float(metrics.get("time_total", "0")) * 1000

        return CaptivePortalResult(
            is_online=is_online,
            http_code=http_code,
            dns_time_ms=dns_time_ms,
            connect_time_ms=connect_time_ms,
            total_time_ms=total_time_ms,
        )
    except Exception:
        return CaptivePortalResult(
            is_online=False,
            http_code=None,
            dns_time_ms=None,
            connect_time_ms=None,
            total_time_ms=None,
        )


async def dns_lookup(hostname: str, timeout: float = 2.0) -> float | None:
    """Perform a DNS lookup and return the time in ms, or None on failure."""
    loop = asyncio.get_running_loop()

    async def timed_lookup() -> float | None:
        try:
            start = loop.time()
            await loop.getaddrinfo(hostname, None)
            end = loop.time()
            elapsed_ms = (end - start) * 1000
            return elapsed_ms
        except socket.gaierror:
            return None

    try:
        result = await asyncio.wait_for(timed_lookup(), timeout=timeout)
        return result
    except TimeoutError:
        return None


async def get_tcp_counts() -> tuple[int, int]:
    """Get TCP connection counts: (established, time_wait).

    Uses netstat instead of psutil since psutil.net_connections()
    requires root privileges on macOS.
    """
    proc = await asyncio.create_subprocess_exec(
        "netstat",
        "-an",
        "-p",
        "tcp",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await proc.communicate()

    established = 0
    time_wait = 0

    for line in stdout.decode().splitlines():
        if "ESTABLISHED" in line:
            established += 1
        elif "TIME_WAIT" in line:
            time_wait += 1

    return established, time_wait


@dataclass(slots=True, frozen=True)
class TcpConnection:
    """A single TCP connection."""

    process: str
    pid: int | None
    local_addr: str
    local_port: str
    remote_addr: str
    remote_port: str
    state: str


async def get_tcp_connections() -> list[TcpConnection]:
    """Get detailed TCP connection info with process names.

    Uses lsof for active connections (has process info) and netstat for
    TIME_WAIT connections (no process - kept by kernel after close).
    """
    async with asyncio.TaskGroup() as tg:
        lsof_task = tg.create_task(_get_lsof_connections())
        netstat_task = tg.create_task(_get_netstat_time_wait())

    lsof_conns = lsof_task.result()
    netstat_conns = netstat_task.result()

    return lsof_conns + netstat_conns


async def _get_lsof_connections() -> list[TcpConnection]:
    """Get TCP connections with process info from lsof."""
    proc = await asyncio.create_subprocess_exec(
        "lsof",
        "-i",
        "TCP",
        "-n",
        "-P",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await proc.communicate()

    connections: list[TcpConnection] = []
    lines = stdout.decode().splitlines()

    for line in lines[1:]:
        is_established = "(ESTABLISHED)" in line
        is_close_wait = "(CLOSE_WAIT)" in line
        if not is_established and not is_close_wait:
            continue

        parts = line.split()
        if len(parts) < 10:
            continue

        # lsof format: COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME (STATE)
        process = parts[0].replace("\\x20", " ")
        pid = _safe_int(parts[1])
        conn_part = parts[-2]
        state = parts[-1].strip("()")

        if "->" not in conn_part:
            continue

        local_part, remote_part = conn_part.split("->", 1)
        local_addr, local_port = _split_lsof_addr(local_part)
        remote_addr, remote_port = _split_lsof_addr(remote_part)

        connections.append(
            TcpConnection(
                process=process,
                pid=pid,
                local_addr=local_addr,
                local_port=local_port,
                remote_addr=remote_addr,
                remote_port=remote_port,
                state=state,
            )
        )

    return connections


async def _get_netstat_time_wait() -> list[TcpConnection]:
    """Get TIME_WAIT connections from netstat (no process info available)."""
    proc = await asyncio.create_subprocess_exec(
        "netstat",
        "-an",
        "-p",
        "tcp",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await proc.communicate()

    connections: list[TcpConnection] = []

    for line in stdout.decode().splitlines():
        if "TIME_WAIT" not in line:
            continue

        parts = line.split()
        if len(parts) < 5:
            continue

        # netstat format: Proto Recv-Q Send-Q Local Foreign (state)
        local_full = parts[3]
        remote_full = parts[4]

        local_addr, local_port = _split_netstat_addr(local_full)
        remote_addr, remote_port = _split_netstat_addr(remote_full)

        connections.append(
            TcpConnection(
                process="-",
                pid=None,
                local_addr=local_addr,
                local_port=local_port,
                remote_addr=remote_addr,
                remote_port=remote_port,
                state="TIME_WAIT",
            )
        )

    return connections


def _split_netstat_addr(addr_port: str) -> tuple[str, str]:
    """Split address.port from netstat format (macOS uses dots)."""
    last_dot = addr_port.rfind(".")
    if last_dot == -1:
        return addr_port, "*"
    return addr_port[:last_dot], addr_port[last_dot + 1 :]


def _safe_int(value: str) -> int | None:
    """Parse int or return None."""
    try:
        return int(value)
    except ValueError:
        return None


def _split_lsof_addr(addr_port: str) -> tuple[str, str]:
    """Split address:port from lsof format (host:port or [ipv6]:port)."""
    # IPv6 format: [::1]:port
    if addr_port.startswith("["):
        bracket_end = addr_port.rfind("]")
        if bracket_end != -1 and bracket_end + 1 < len(addr_port):
            addr = addr_port[1:bracket_end]
            port = addr_port[bracket_end + 2 :]  # skip ]:
            return addr, port
        return addr_port, "*"

    # IPv4 format: host:port
    last_colon = addr_port.rfind(":")
    if last_colon == -1:
        return addr_port, "*"
    return addr_port[:last_colon], addr_port[last_colon + 1 :]


def get_network_io() -> tuple[int, int]:
    """Get network I/O bytes: (bytes_recv, bytes_sent)."""
    counters = psutil.net_io_counters()
    return counters.bytes_recv, counters.bytes_sent


@dataclass(slots=True, frozen=True)
class InterfaceStats:
    """Network statistics for a single interface."""

    name: str
    bytes_recv: int
    bytes_sent: int


def get_all_interface_stats(min_bytes: int = 10000) -> list[InterfaceStats]:
    """Get network stats for all active interfaces.

    Args:
        min_bytes: Minimum total bytes for an interface to be considered active.

    Returns:
        List of InterfaceStats for active interfaces (excluding loopback).
    """
    result: list[InterfaceStats] = []
    net_io = psutil.net_io_counters(pernic=True)

    for name, stats in net_io.items():
        if name.startswith("lo"):
            continue

        total_bytes = stats.bytes_recv + stats.bytes_sent
        if total_bytes < min_bytes:
            continue

        result.append(
            InterfaceStats(
                name=name,
                bytes_recv=stats.bytes_recv,
                bytes_sent=stats.bytes_sent,
            )
        )

    result.sort(key=lambda x: x.name)
    return result


@dataclass(slots=True, frozen=True)
class ProviderMetrics:
    """Metrics from checking a provider."""

    provider: InternetProvider
    is_online: bool
    dns_ms: float | None
    connect_ms: float | None
    total_ms: float | None


async def check_provider(
    provider: InternetProvider,
    timeout: float = 5.0,
) -> ProviderMetrics:
    """Check a single provider and return metrics."""
    info = PROVIDERS[provider]

    if info.captive_portal_url is None:
        ping_result = await ping_once(target=info.ping_target, timeout=timeout)
        return ProviderMetrics(
            provider=provider,
            is_online=ping_result is not None,
            dns_ms=None,
            connect_ms=None,
            total_ms=ping_result,
        )

    result = await check_captive_portal(url=info.captive_portal_url, timeout=timeout)
    return ProviderMetrics(
        provider=provider,
        is_online=result.is_online,
        dns_ms=result.dns_time_ms,
        connect_ms=result.connect_time_ms,
        total_ms=result.total_time_ms,
    )


async def check_all_providers(timeout: float = 5.0) -> list[ProviderMetrics]:
    """Check all providers concurrently and return metrics."""
    providers: list[InternetProvider] = list(InternetProvider)

    async def check_one(provider: InternetProvider) -> ProviderMetrics:
        try:
            return await check_provider(provider=provider, timeout=timeout)
        except Exception:
            return ProviderMetrics(
                provider=provider,
                is_online=False,
                dns_ms=None,
                connect_ms=None,
                total_ms=None,
            )

    async with asyncio.TaskGroup() as tg:
        tasks = [tg.create_task(check_one(p)) for p in providers]

    return [t.result() for t in tasks]


def format_bytes_rate(bytes_per_sec: float) -> str:
    """Format bytes/sec as human readable string."""
    if bytes_per_sec >= 1_000_000:
        return f"{bytes_per_sec / 1_000_000:.1f} MB/s"
    elif bytes_per_sec >= 1_000:
        return f"{bytes_per_sec / 1_000:.1f} KB/s"
    else:
        return f"{bytes_per_sec:.0f} B/s"
