"""Textual App for the network monitor dashboard."""

import asyncio
import shutil
import tempfile
from pathlib import Path
from typing import Any
from typing import override

from textual.app import App
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.containers import VerticalScroll
from textual.events import Resize
from textual.widgets import Footer
from textual.widgets import Header

from constats.collectors import PROVIDERS
from constats.collectors import InternetProvider
from constats.collectors import check_provider
from constats.collectors import dns_lookup
from constats.collectors import get_all_interface_stats
from constats.collectors import get_dns_server
from constats.collectors import get_gateway
from constats.collectors import get_tcp_connections
from constats.collectors import get_tcp_counts
from constats.collectors import get_wifi_details
from constats.collectors import get_wifi_info
from constats.collectors import get_wired_ips
from constats.collectors import ping_once
from constats.store import MetricStore
from constats.widgets import AddressesSection
from constats.widgets import DnsSection
from constats.widgets import LeftColumn
from constats.widgets import NetworkSection
from constats.widgets import ProvidersSection
from constats.widgets import RightColumn
from constats.widgets import RouterSection
from constats.widgets import SpeedTestModal
from constats.widgets import TcpConnectionData
from constats.widgets import TcpConnectionsModal
from constats.widgets import TcpSection
from constats.widgets import WifiDetailsData
from constats.widgets import WifiHeader
from constats.widgets import WifiInfoModal

NARROW_WIDTH = 100

# Collection intervals in seconds
PING_INTERVAL = 1.0
DNS_INTERVAL = 1.0
TCP_INTERVAL = 1.0
IFACE_INTERVAL = 1.0
WIFI_DETAILS_INTERVAL = 7.0
PROVIDERS_INTERVAL = 5.0

# Prune metrics older than 6 hours
PRUNE_MAX_AGE_MS = 6 * 3_600_000
PRUNE_INTERVAL = 600.0


class NetworkMonitorApp(App[None]):
    """Network monitoring dashboard application."""

    CSS_PATH = "styles.tcss"
    TITLE = "Network Monitor"
    BINDINGS = [
        ("q", "quit", "Quit"),
        ("r", "refresh", "Refresh"),
        ("s", "speed_test", "Speed Test"),
        ("t", "show_tcp_connections", "TCP Details"),
        ("w", "show_wifi_info", "WiFi Info"),
    ]

    def __init__(
        self,
        dns_hostname: str = "google.com",
        interval: float = 1.0,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)

        self.dns_hostname = dns_hostname
        self.interval = interval

        self.gateway: str | None = None
        self.dns_server: str | None = None

        self._db_dir = tempfile.mkdtemp(prefix="constats_")
        db_path = Path(self._db_dir) / "metrics.db"
        self.store = MetricStore(db_path=db_path)

        # Track last-seen ts per metric type to avoid pushing stale
        # values into widget history (which would inflate sparklines).
        self._last_seen_ts: dict[str, int] = {}

    @override
    def compose(self) -> ComposeResult:
        yield Header()
        with VerticalScroll(id="main-scroll"):
            yield WifiHeader(id="wifi")
            with Horizontal(id="columns"):
                with LeftColumn():
                    yield RouterSection(title="Router", id="router")
                    with Horizontal(id="providers-addresses"):
                        yield ProvidersSection(id="providers")
                        yield AddressesSection(id="addresses")
                with RightColumn():
                    yield DnsSection(id="dns")
                    yield TcpSection(id="tcp")
                    yield NetworkSection(id="network")
        yield Footer()

    async def on_mount(self) -> None:
        await self._init_network_info()
        self._update_layout()

        # Launch independent collection workers
        self.run_worker(self._collect_ping_loop(), exclusive=False, name="ping")
        self.run_worker(self._collect_dns_loop(), exclusive=False, name="dns")
        self.run_worker(self._collect_tcp_loop(), exclusive=False, name="tcp")
        self.run_worker(self._collect_iface_loop(), exclusive=False, name="iface")
        self.run_worker(self._collect_wifi_details_loop(), exclusive=False, name="wifi")
        self.run_worker(
            self._collect_providers_loop(), exclusive=False, name="providers"
        )

        # Render from store on a fixed interval
        self.set_interval(interval=self.interval, callback=self._render_from_store)

        # Periodic pruning
        self.set_interval(interval=PRUNE_INTERVAL, callback=self._prune_store)

    def on_unmount(self) -> None:
        self.store.close()
        shutil.rmtree(self._db_dir, ignore_errors=True)

    def on_resize(self, event: Resize) -> None:
        self._update_layout(width=event.size.width)

    def _update_layout(self, width: int | None = None) -> None:
        """Update layout based on terminal width."""
        if width is None:
            width = self.size.width
        is_narrow = width < NARROW_WIDTH

        left_col = self.query_one(LeftColumn)
        right_col = self.query_one(RightColumn)
        columns = self.query_one("#columns", Horizontal)

        prov_addr = self.query_one("#providers-addresses", Horizontal)

        if is_narrow:
            columns.add_class("narrow")
            left_col.add_class("narrow")
            right_col.add_class("narrow")
            prov_addr.add_class("narrow")
        else:
            columns.remove_class("narrow")
            left_col.remove_class("narrow")
            right_col.remove_class("narrow")
            prov_addr.remove_class("narrow")

    # ── Initialization ──────────────────────────────────────────────────

    async def _init_network_info(self) -> None:
        self.gateway = await get_gateway()
        self.dns_server = await get_dns_server()
        ssid, band = await get_wifi_info()

        self.store.insert(
            metric_type="network_info",
            data={"gateway": self.gateway, "dns_server": self.dns_server},
        )
        self.store.insert(
            metric_type="wifi_info",
            data={"ssid": ssid, "band": band},
        )

        router_section = self.query_one("#router", RouterSection)
        router_section.subtitle = self.gateway or "Unknown"

        dns_section = self.query_one("#dns", DnsSection)
        dns_section.subtitle = self.dns_server or "Unknown"

        wifi_header = self.query_one("#wifi", WifiHeader)
        wifi_header.update_info(ssid=ssid, band=band)

    # ── Collection workers ──────────────────────────────────────────────

    async def _collect_ping_loop(self) -> None:
        while True:
            if self.gateway:
                try:
                    latency = await ping_once(target=self.gateway)
                except Exception:
                    latency = None
                self.store.insert(
                    metric_type="router_ping",
                    data={"latency_ms": latency},
                )
            await asyncio.sleep(PING_INTERVAL)

    async def _collect_dns_loop(self) -> None:
        while True:
            try:
                lookup_ms = await dns_lookup(hostname=self.dns_hostname)
            except Exception:
                lookup_ms = None
            self.store.insert(
                metric_type="dns_lookup",
                data={"lookup_ms": lookup_ms},
            )
            await asyncio.sleep(DNS_INTERVAL)

    async def _collect_tcp_loop(self) -> None:
        while True:
            try:
                established, time_wait = await get_tcp_counts()
            except Exception:
                established, time_wait = 0, 0
            self.store.insert(
                metric_type="tcp_counts",
                data={"established": established, "time_wait": time_wait},
            )
            await asyncio.sleep(TCP_INTERVAL)

    async def _collect_iface_loop(self) -> None:
        while True:
            try:
                iface_stats = get_all_interface_stats()
                for iface in iface_stats:
                    self.store.insert(
                        metric_type="interface_stats",
                        data={
                            "name": iface.name,
                            "bytes_recv": iface.bytes_recv,
                            "bytes_sent": iface.bytes_sent,
                        },
                    )
            except Exception:
                pass
            await asyncio.sleep(IFACE_INTERVAL)

    async def _collect_wifi_details_loop(self) -> None:
        while True:
            try:
                async with asyncio.TaskGroup() as tg:
                    details_task = tg.create_task(get_wifi_details())
                    wired_task = tg.create_task(get_wired_ips())
                details = details_task.result()
                wired_ips = wired_task.result()
                self.store.insert(
                    metric_type="wifi_details",
                    data={
                        "ip_address": details.ip_address,
                        "channel": details.channel,
                        "rssi": details.rssi,
                        "noise": details.noise,
                        "tx_rate": details.tx_rate,
                        "phy_mode": details.phy_mode,
                        "mcs_index": details.mcs_index,
                        "band": details.band,
                    },
                )
                self.store.insert(
                    metric_type="local_addresses",
                    data={
                        "wifi_ip": details.ip_address,
                        "wired_ips": wired_ips,
                    },
                )
            except Exception:
                pass
            await asyncio.sleep(WIFI_DETAILS_INTERVAL)

    async def _collect_providers_loop(self) -> None:
        while True:
            try:
                async with asyncio.TaskGroup() as tg:
                    for provider in InternetProvider:
                        tg.create_task(self._collect_single_provider(provider=provider))
            except Exception:
                pass
            await asyncio.sleep(PROVIDERS_INTERVAL)

    async def _collect_single_provider(self, *, provider: InternetProvider) -> None:
        provider_info = PROVIDERS.get(provider)
        provider_name = provider_info.name if provider_info else str(provider)

        try:
            metrics = await check_provider(provider=provider, timeout=5.0)
        except Exception:
            metrics = None

        if metrics:
            self.store.insert(
                metric_type="provider_check",
                data={
                    "provider": provider_name,
                    "is_online": metrics.is_online,
                    "dns_ms": metrics.dns_ms,
                    "connect_ms": metrics.connect_ms,
                    "total_ms": metrics.total_ms,
                },
            )
        else:
            self.store.insert(
                metric_type="provider_check",
                data={
                    "provider": provider_name,
                    "is_online": False,
                    "dns_ms": None,
                    "connect_ms": None,
                    "total_ms": None,
                },
            )

    # ── Render from store ───────────────────────────────────────────────

    def _prune_store(self) -> None:
        self.store.prune(max_age_ms=PRUNE_MAX_AGE_MS)

    def _is_new(self, metric_type: str, row: dict[str, Any]) -> bool:
        """Return True if this row has a newer ts than the last one we saw."""
        ts = int(row["ts"])
        prev = self._last_seen_ts.get(metric_type, -1)
        if ts <= prev:
            return False
        self._last_seen_ts[metric_type] = ts
        return True

    def _render_from_store(self) -> None:
        """Read latest metrics from store and update UI widgets."""
        self._render_router()
        self._render_dns()
        self._render_tcp()
        self._render_network()
        self._render_wifi_details()
        self._render_addresses()
        self._render_providers()

    def _render_router(self) -> None:
        latest_ping = self.store.get_latest(metric_type="router_ping")
        if latest_ping is None:
            return

        is_new_ping = self._is_new(metric_type="router_ping", row=latest_ping)
        router_section = self.query_one("#router", RouterSection)

        if is_new_ping:
            latency = latest_ping.get("latency_ms")
            jitter = self.store.compute_jitter(window=10)
            loss = self.store.compute_loss(window=20)
            router_section.update_ping(latency=latency, jitter=jitter, loss=loss)

    def _render_dns(self) -> None:
        latest_dns = self.store.get_latest(metric_type="dns_lookup")
        if latest_dns is None:
            return
        if not self._is_new(metric_type="dns_lookup", row=latest_dns):
            return

        dns_section = self.query_one("#dns", DnsSection)
        dns_section.update_lookup(lookup_time=latest_dns.get("lookup_ms"))

    def _render_tcp(self) -> None:
        latest_tcp = self.store.get_latest(metric_type="tcp_counts")
        if latest_tcp is None:
            return
        if not self._is_new(metric_type="tcp_counts", row=latest_tcp):
            return

        tcp_section = self.query_one("#tcp", TcpSection)
        tcp_section.update_counts(
            established=latest_tcp["established"],
            time_wait=latest_tcp["time_wait"],
        )

    def _render_network(self) -> None:
        # Interface stats share a metric_type but have per-interface rows.
        # Use the latest overall interface_stats ts as the freshness check.
        latest_iface = self.store.get_latest(metric_type="interface_stats")
        if latest_iface is None:
            return
        if not self._is_new(metric_type="interface_stats", row=latest_iface):
            return

        rates = self.store.compute_interface_rates()
        network_section = self.query_one("#network", NetworkSection)
        for iface_name, (down_rate, up_rate) in rates.items():
            network_section.update_interface(
                iface_name=iface_name,
                down_rate=down_rate,
                up_rate=up_rate,
            )

    def _render_wifi_details(self) -> None:
        latest_wifi = self.store.get_latest(metric_type="wifi_details")
        if latest_wifi is None:
            return
        if not self._is_new(metric_type="wifi_details", row=latest_wifi):
            return

        router_section = self.query_one("#router", RouterSection)
        router_section.update_wifi_details(
            WifiDetailsData(
                ip_address=latest_wifi.get("ip_address"),
                channel=latest_wifi.get("channel"),
                rssi=latest_wifi.get("rssi"),
                noise=latest_wifi.get("noise"),
                tx_rate=latest_wifi.get("tx_rate"),
                phy_mode=latest_wifi.get("phy_mode"),
                mcs_index=latest_wifi.get("mcs_index"),
            )
        )

    def _render_addresses(self) -> None:
        latest = self.store.get_latest(metric_type="local_addresses")
        if latest is None:
            return
        if not self._is_new(metric_type="local_addresses", row=latest):
            return

        addresses_section = self.query_one("#addresses", AddressesSection)
        addresses_section.update_addresses(
            wifi_ip=latest.get("wifi_ip"),
            wired_ips=latest.get("wired_ips", []),
        )

    def _render_providers(self) -> None:
        latest_provider = self.store.get_latest(metric_type="provider_check")
        if latest_provider is None:
            return
        if not self._is_new(metric_type="provider_check", row=latest_provider):
            return

        provider_rows = self.store.get_latest_per_key(
            metric_type="provider_check",
            key="provider",
        )
        providers_section = self.query_one("#providers", ProvidersSection)
        for p in provider_rows:
            providers_section.update_provider(
                provider_name=p["provider"],
                is_online=p["is_online"],
                dns_ms=p.get("dns_ms"),
                connect_ms=p.get("connect_ms"),
                total_ms=p.get("total_ms"),
            )

    # ── Actions ─────────────────────────────────────────────────────────

    def action_refresh(self) -> None:
        self._render_from_store()

    def action_show_tcp_connections(self) -> None:
        self.run_worker(self._show_tcp_connections_worker(), exclusive=False)

    async def _show_tcp_connections_worker(self) -> None:
        connections = await get_tcp_connections()
        connection_data = [
            TcpConnectionData(
                process=c.process,
                pid=c.pid,
                local_addr=c.local_addr,
                local_port=c.local_port,
                remote_addr=c.remote_addr,
                remote_port=c.remote_port,
                state=c.state,
            )
            for c in connections
        ]
        self.push_screen(TcpConnectionsModal(connections=connection_data))

    def on_tcp_section_show_connections(self) -> None:
        self.action_show_tcp_connections()

    def action_speed_test(self) -> None:
        self.push_screen(SpeedTestModal(store=self.store))

    def action_show_wifi_info(self) -> None:
        self.push_screen(WifiInfoModal())

    def on_router_section_show_wifi_info(self) -> None:
        self.action_show_wifi_info()


def run_app(
    dns_hostname: str = "google.com",
    interval: float = 1.0,
) -> None:
    """Run the network monitor application."""
    app = NetworkMonitorApp(
        dns_hostname=dns_hostname,
        interval=interval,
    )
    app.run()
