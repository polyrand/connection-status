"""Textual App for the network monitor dashboard."""

import asyncio
from dataclasses import dataclass
from typing import Any
from typing import cast
from typing import override

from textual.app import App
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.containers import VerticalScroll
from textual.events import Resize
from textual.widgets import Footer
from textual.widgets import Header
from textual.worker import Worker
from textual.worker import (
    get_current_worker,  # pyright: ignore[reportUnknownVariableType]
)

from constats.collectors import PROVIDERS
from constats.collectors import InternetProvider
from constats.collectors import WifiDetails
from constats.collectors import check_provider
from constats.collectors import dns_lookup
from constats.collectors import get_all_interface_stats
from constats.collectors import get_dns_server
from constats.collectors import get_gateway
from constats.collectors import get_tcp_connections
from constats.collectors import get_tcp_counts
from constats.collectors import get_wifi_details
from constats.collectors import get_wifi_info
from constats.collectors import ping_once
from constats.widgets import DnsSection
from constats.widgets import LeftColumn
from constats.widgets import NetworkSection
from constats.widgets import ProvidersSection
from constats.widgets import RightColumn
from constats.widgets import RouterSection
from constats.widgets import TcpConnectionData
from constats.widgets import TcpConnectionsModal
from constats.widgets import TcpSection
from constats.widgets import WifiDetailsData
from constats.widgets import WifiHeader
from constats.widgets import WifiInfoModal

NARROW_WIDTH = 100


class JitterCalculator:
    """Calculate jitter from a series of latency measurements."""

    def __init__(self, window_size: int = 10) -> None:
        self.window_size = window_size
        self.values: list[float] = []

    def add(self, value: float | None) -> float | None:
        if value is None:
            return None

        self.values.append(value)
        if len(self.values) > self.window_size:
            self.values = self.values[-self.window_size :]

        if len(self.values) < 2:
            return 0.0

        diffs = [
            abs(self.values[i] - self.values[i - 1]) for i in range(1, len(self.values))
        ]
        return sum(diffs) / len(diffs)


class LossCalculator:
    """Calculate packet loss percentage over a window."""

    def __init__(self, window_size: int = 20) -> None:
        self.window_size = window_size
        self.results: list[bool] = []

    def add(self, success: bool) -> float:
        self.results.append(success)
        if len(self.results) > self.window_size:
            self.results = self.results[-self.window_size :]

        if not self.results:
            return 0.0

        failures = sum(1 for r in self.results if not r)
        return (failures / len(self.results)) * 100


@dataclass
class InterfaceState:
    """Tracks previous stats for rate calculation."""

    last_bytes_recv: int
    last_bytes_sent: int


PROVIDER_CHECK_INTERVAL = 5
WIFI_DETAILS_INTERVAL = 10


class NetworkMonitorApp(App[None]):
    """Network monitoring dashboard application."""

    CSS_PATH = "styles.tcss"
    TITLE = "Network Monitor"
    BINDINGS = [
        ("q", "quit", "Quit"),
        ("r", "refresh", "Refresh"),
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

        self.router_jitter = JitterCalculator()
        self.router_loss = LossCalculator()

        self.interface_states: dict[str, InterfaceState] = {}
        self.last_io_time = 0.0
        self.tick_count = 0

    @override
    def compose(self) -> ComposeResult:
        yield Header()
        with VerticalScroll(id="main-scroll"):
            yield WifiHeader(id="wifi")
            with Horizontal(id="columns"):
                with LeftColumn():
                    yield RouterSection(title="Router", id="router")
                    yield ProvidersSection(id="providers")
                with RightColumn():
                    yield DnsSection(id="dns")
                    yield TcpSection(id="tcp")
                    yield NetworkSection(id="network")
        yield Footer()

    async def on_mount(self) -> None:
        await self._init_network_info()
        self._update_layout()
        self.set_interval(interval=self.interval, callback=self.collect_metrics)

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

        if is_narrow:
            columns.add_class("narrow")
            left_col.add_class("narrow")
            right_col.add_class("narrow")
        else:
            columns.remove_class("narrow")
            left_col.remove_class("narrow")
            right_col.remove_class("narrow")

    async def _init_network_info(self) -> None:
        self.gateway = await get_gateway()
        self.dns_server = await get_dns_server()
        ssid, band = await get_wifi_info()
        wifi_details = await get_wifi_details()

        router_section = self.query_one("#router", RouterSection)
        router_section.subtitle = self.gateway or "Unknown"
        router_section.update_wifi_details(
            WifiDetailsData(
                ip_address=wifi_details.ip_address,
                channel=wifi_details.channel,
                rssi=wifi_details.rssi,
                noise=wifi_details.noise,
                tx_rate=wifi_details.tx_rate,
                phy_mode=wifi_details.phy_mode,
                mcs_index=wifi_details.mcs_index,
            )
        )

        dns_section = self.query_one("#dns", DnsSection)
        dns_section.subtitle = self.dns_server or "Unknown"

        wifi_header = self.query_one("#wifi", WifiHeader)
        wifi_header.update_info(ssid=ssid, band=band)

        iface_stats = get_all_interface_stats()
        for iface in iface_stats:
            self.interface_states[iface.name] = InterfaceState(
                last_bytes_recv=iface.bytes_recv,
                last_bytes_sent=iface.bytes_sent,
            )
        self.last_io_time = asyncio.get_running_loop().time()

    async def _check_and_update_provider(self, provider: InternetProvider) -> None:
        """Check a single provider and update UI immediately."""
        try:
            metrics = await check_provider(provider=provider, timeout=5.0)
        except Exception:
            metrics = None

        provider_info = PROVIDERS.get(provider)
        provider_name = provider_info.name if provider_info else str(provider)
        providers_section = self.query_one("#providers", ProvidersSection)

        if metrics:
            providers_section.update_provider(
                provider_name=provider_name,
                is_online=metrics.is_online,
                dns_ms=metrics.dns_ms,
                connect_ms=metrics.connect_ms,
                total_ms=metrics.total_ms,
            )
        else:
            providers_section.update_provider(
                provider_name=provider_name,
                is_online=False,
                dns_ms=None,
                connect_ms=None,
                total_ms=None,
            )

    def collect_metrics(self) -> None:
        self.run_worker(self._collect_metrics_worker(), exclusive=True)

    async def _collect_metrics_worker(self) -> None:
        worker = cast(Worker[None], get_current_worker())
        self.tick_count += 1

        async def safe_call(coro: Any) -> Any:
            try:
                return await coro
            except Exception:
                return None

        should_check_providers = (self.tick_count % PROVIDER_CHECK_INTERVAL) == 1
        should_check_wifi = (self.tick_count % WIFI_DETAILS_INTERVAL) == 1

        router_ping_task = None
        dns_task = None
        wifi_details_task = None

        async with asyncio.TaskGroup() as tg:
            if self.gateway:
                router_ping_task = tg.create_task(
                    safe_call(ping_once(target=self.gateway))
                )

            dns_task = tg.create_task(
                safe_call(dns_lookup(hostname=self.dns_hostname))
            )

            if should_check_wifi:
                wifi_details_task = tg.create_task(safe_call(get_wifi_details()))

            if should_check_providers:
                for provider in InternetProvider:
                    tg.create_task(self._check_and_update_provider(provider=provider))

        if worker.is_cancelled:
            return

        router_ping = router_ping_task.result() if router_ping_task else None
        dns_time = dns_task.result()
        wifi_details = wifi_details_task.result() if wifi_details_task else None

        router_jitter_val: float | None = None
        router_loss_val: float = 0.0
        if self.gateway:
            router_jitter_val = self.router_jitter.add(router_ping)
            router_loss_val = self.router_loss.add(router_ping is not None)

        tcp_established, tcp_time_wait = await get_tcp_counts()

        current_time = asyncio.get_running_loop().time()
        elapsed = current_time - self.last_io_time
        self.last_io_time = current_time

        iface_stats = get_all_interface_stats()
        interface_rates: dict[str, tuple[float, float]] = {}

        for iface in iface_stats:
            state = self.interface_states.get(iface.name)
            if state is None:
                self.interface_states[iface.name] = InterfaceState(
                    last_bytes_recv=iface.bytes_recv,
                    last_bytes_sent=iface.bytes_sent,
                )
                interface_rates[iface.name] = (0.0, 0.0)
            elif elapsed > 0:
                down_rate = (iface.bytes_recv - state.last_bytes_recv) / elapsed
                up_rate = (iface.bytes_sent - state.last_bytes_sent) / elapsed
                interface_rates[iface.name] = (down_rate, up_rate)
                state.last_bytes_recv = iface.bytes_recv
                state.last_bytes_sent = iface.bytes_sent
                self.interface_states[iface.name] = state
            else:
                interface_rates[iface.name] = (0.0, 0.0)

        self._update_ui(
            router_ping=router_ping,
            router_jitter=router_jitter_val,
            router_loss=router_loss_val,
            dns_time=dns_time,
            tcp_established=tcp_established,
            tcp_time_wait=tcp_time_wait,
            interface_rates=interface_rates,
            wifi_details=wifi_details,
        )

    def _update_ui(
        self,
        router_ping: float | None,
        router_jitter: float | None,
        router_loss: float,
        dns_time: float | None,
        tcp_established: int,
        tcp_time_wait: int,
        interface_rates: dict[str, tuple[float, float]],
        wifi_details: WifiDetails | None = None,
    ) -> None:
        router_section = self.query_one("#router", RouterSection)
        router_section.update_ping(
            latency=router_ping,
            jitter=router_jitter,
            loss=router_loss,
        )

        if wifi_details is not None:
            router_section.update_wifi_details(
                WifiDetailsData(
                    ip_address=wifi_details.ip_address,
                    channel=wifi_details.channel,
                    rssi=wifi_details.rssi,
                    noise=wifi_details.noise,
                    tx_rate=wifi_details.tx_rate,
                    phy_mode=wifi_details.phy_mode,
                    mcs_index=wifi_details.mcs_index,
                )
            )

        dns_section = self.query_one("#dns", DnsSection)
        dns_section.update_lookup(lookup_time=dns_time)

        tcp_section = self.query_one("#tcp", TcpSection)
        tcp_section.update_counts(established=tcp_established, time_wait=tcp_time_wait)

        network_section = self.query_one("#network", NetworkSection)
        for iface_name, (down_rate, up_rate) in interface_rates.items():
            network_section.update_interface(
                iface_name=iface_name,
                down_rate=down_rate,
                up_rate=up_rate,
            )

    def action_refresh(self) -> None:
        self.collect_metrics()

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
