"""Compound widgets for the network monitor dashboard."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Any
from typing import cast
from typing import override

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.containers import Vertical
from textual.containers import VerticalScroll
from textual.message import Message
from textual.reactive import reactive
from textual.screen import ModalScreen
from textual.widgets import DataTable
from textual.widgets import Label
from textual.widgets import ProgressBar
from textual.widgets import Sparkline
from textual.widgets import Static

if TYPE_CHECKING:
    from constats.collectors import SpeedTestProgress
    from constats.collectors import SpeedTestResult
    from constats.store import MetricStore


class CompactMetricRow(Horizontal):
    """A compact row displaying: label, value, sparkline."""

    HISTORY_SIZE = 40

    label_text: reactive[str] = reactive("Metric")
    value: reactive[float | None] = reactive(None)
    unit: reactive[str] = reactive("ms")
    history: reactive[list[float]] = reactive(list)  # type: ignore[assignment]

    threshold_good: reactive[float] = reactive(30.0)
    threshold_warning: reactive[float] = reactive(100.0)

    def __init__(
        self,
        label: str = "Metric",
        unit: str = "ms",
        threshold_good: float = 30.0,
        threshold_warning: float = 100.0,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.label_text = label
        self.unit = unit
        self.threshold_good = threshold_good
        self.threshold_warning = threshold_warning

    @override
    def compose(self) -> ComposeResult:
        yield Label(self.label_text, classes="metric-label")
        yield Label("--", classes="metric-value")
        yield Sparkline([], classes="metric-sparkline")

    def watch_value(self, value: float | None) -> None:
        value_label = self.query_one(".metric-value", Label)

        if value is None:
            value_label.update("--")
        else:
            value_label.update(f"{value:.1f}")

        if value is not None:
            new_history = self.history[-self.HISTORY_SIZE :] + [value]
            self.history = new_history

        self._update_status_class()

    def watch_history(self, history: list[float]) -> None:
        sparkline = self.query_one(Sparkline)
        sparkline.data = history

    def _update_status_class(self) -> None:
        self.remove_class("good", "warning", "critical")

        if self.value is None:
            self.add_class("critical")
        elif self.value < self.threshold_good:
            self.add_class("good")
        elif self.value < self.threshold_warning:
            self.add_class("warning")
        else:
            self.add_class("critical")


class LossMetricRow(CompactMetricRow):
    """CompactMetricRow specialized for packet loss percentage."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            label="Loss",
            unit="%",
            threshold_good=0.1,
            threshold_warning=5.0,
            **kwargs,
        )

    @override
    def watch_value(self, value: float | None) -> None:
        value_label = self.query_one(".metric-value", Label)

        if value is None:
            value_label.update("--")
        else:
            value_label.update(f"{value:.0f}%")

        if value is not None:
            new_history = self.history[-self.HISTORY_SIZE :] + [value]
            self.history = new_history

        self._update_status_class()


class SpeedMetricRow(CompactMetricRow):
    """CompactMetricRow specialized for network speed."""

    raw_value: reactive[float] = reactive(0.0)

    def __init__(
        self,
        label: str = "Speed",
        **kwargs: Any,
    ) -> None:
        super().__init__(
            label=label,
            unit="",
            threshold_good=float("inf"),
            threshold_warning=float("inf"),
            **kwargs,
        )

    def update_speed(self, bytes_per_sec: float) -> None:
        self.raw_value = bytes_per_sec
        formatted = self._format_speed(bytes_per_sec)
        value_label = self.query_one(".metric-value", Label)
        value_label.update(formatted)

        new_history = self.history[-self.HISTORY_SIZE :] + [bytes_per_sec]
        self.history = new_history

        self.remove_class("good", "warning", "critical")
        self.add_class("good")

    def _format_speed(self, bytes_per_sec: float) -> str:
        if bytes_per_sec >= 1_000_000:
            return f"{bytes_per_sec / 1_000_000:.1f}M"
        elif bytes_per_sec >= 1_000:
            return f"{bytes_per_sec / 1_000:.0f}K"
        else:
            return f"{bytes_per_sec:.0f}B"


class CompactSection(Static):
    """A compact section containing metrics."""

    title: reactive[str] = reactive("Section")
    subtitle: reactive[str] = reactive("")

    def __init__(
        self,
        title: str = "Section",
        subtitle: str = "",
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.title = title
        self.subtitle = subtitle

    @override
    def compose(self) -> ComposeResult:
        yield Label(self._format_title(), classes="section-title")
        yield CompactMetricRow(label="Ping", unit="ms", id="ping")
        yield CompactMetricRow(
            label="Jitter",
            unit="ms",
            threshold_good=10.0,
            threshold_warning=30.0,
            id="jitter",
        )
        yield LossMetricRow(id="loss")

    def _format_title(self) -> str:
        if self.subtitle:
            return f"{self.title} [{self.subtitle}]"
        return self.title

    def watch_subtitle(self, subtitle: str) -> None:
        try:
            title_label = self.query_one(".section-title", Label)
            title_label.update(self._format_title())
        except Exception:
            pass

    def update_ping(
        self,
        latency: float | None,
        jitter: float | None = None,
        loss: float | None = None,
    ) -> None:
        ping_row = self.query_one("#ping", CompactMetricRow)
        ping_row.value = latency

        if jitter is not None:
            jitter_row = self.query_one("#jitter", CompactMetricRow)
            jitter_row.value = jitter

        if loss is not None:
            loss_row = self.query_one("#loss", LossMetricRow)
            loss_row.value = loss


WIFI_INFO_EXPLANATIONS = """
Ping (Latency)
  Round-trip time to the router in milliseconds. Lower is better.
  < 10ms: Excellent | 10-30ms: Good | 30-100ms: Fair | > 100ms: Poor

Jitter
  Variation in latency over time. Lower is better. High jitter causes
  choppy video calls and laggy games even with good average latency.
  < 5ms: Excellent | 5-10ms: Good | 10-30ms: Fair | > 30ms: Poor

Loss
  Percentage of packets that fail to reach the router. Should be 0%.
  Any packet loss indicates network problems or interference.

IP Address
  Your device's local network address assigned by the router.

Channel
  The WiFi frequency channel and bandwidth (e.g., "100 (5GHz, 80MHz)").
  Lower channels (1-14) are 2.4 GHz, higher (36-177) are 5 GHz.

RSSI (Received Signal Strength Indicator)
  Signal strength in dBm. Higher (closer to 0) is better.
  -30 to -50: Excellent | -50 to -60: Good | -60 to -70: Fair | < -70: Weak

Noise
  Background interference level in dBm. Lower (more negative) is better.
  The difference between RSSI and Noise is the SNR (Signal-to-Noise Ratio).

TX Rate
  Current transmission speed in Mbps. Varies based on signal quality,
  distance, and interference.

PHY Mode
  Physical layer protocol version.
  802.11b/g: Legacy 2.4 GHz | 802.11n: WiFi 4 | 802.11ac: WiFi 5 | 802.11ax: WiFi 6

MCS Index
  Modulation and Coding Scheme index. Higher values indicate faster
  modulation but require better signal quality. Range: 0-9 for 802.11ac.
""".strip()


class WifiInfoModal(ModalScreen[None]):
    """Modal showing WiFi metric explanations."""

    BINDINGS = [
        ("escape", "dismiss", "Close"),
        ("q", "dismiss", "Close"),
        ("w", "dismiss", "Close"),
        ("up", "scroll_up", "Scroll Up"),
        ("down", "scroll_down", "Scroll Down"),
        ("k", "scroll_up", "Scroll Up"),
        ("j", "scroll_down", "Scroll Down"),
    ]

    @override
    def compose(self) -> ComposeResult:
        with Vertical(id="wifi-modal-container"):
            yield Label("WiFi Info (press q/w/ESC to close)", id="wifi-modal-title")
            with VerticalScroll(id="wifi-modal-scroll"):
                yield Static(WIFI_INFO_EXPLANATIONS, id="wifi-explanation")

    @override
    def action_scroll_up(self) -> None:
        scroll = self.query_one("#wifi-modal-scroll", VerticalScroll)
        scroll.scroll_up(animate=False)

    @override
    def action_scroll_down(self) -> None:
        scroll = self.query_one("#wifi-modal-scroll", VerticalScroll)
        scroll.scroll_down(animate=False)


@dataclass(slots=True, frozen=True)
class WifiDetailsData:
    """Data for WiFi details display."""

    ip_address: str | None
    channel: str | None
    rssi: int | None
    noise: int | None
    tx_rate: int | None
    phy_mode: str | None
    mcs_index: int | None


class RouterSection(Static):
    """Router section with ping metrics and WiFi details."""

    class ShowWifiInfo(Message):
        """Message posted when user wants to see WiFi info explanations."""

        pass

    title: reactive[str] = reactive("Router")
    subtitle: reactive[str] = reactive("")

    def __init__(
        self,
        title: str = "Router",
        subtitle: str = "",
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.title = title
        self.subtitle = subtitle

    @override
    def compose(self) -> ComposeResult:
        yield Label(
            self._format_title(),
            classes="section-title router-clickable",
        )
        yield CompactMetricRow(label="Ping", unit="ms", id="ping")
        yield CompactMetricRow(
            label="Jitter",
            unit="ms",
            threshold_good=10.0,
            threshold_warning=30.0,
            id="jitter",
        )
        yield LossMetricRow(id="loss")
        with Horizontal(classes="wifi-details-row"):
            yield Label("Ch", classes="wifi-detail-label")
            yield Label("--", id="wifi-channel", classes="wifi-detail-value")
            yield Label("RSSI", classes="wifi-detail-label")
            yield Label("--", id="wifi-rssi", classes="wifi-detail-value")
        with Horizontal(classes="wifi-details-row"):
            yield Label("Noise", classes="wifi-detail-label")
            yield Label("--", id="wifi-noise", classes="wifi-detail-value")
            yield Label("TX", classes="wifi-detail-label")
            yield Label("--", id="wifi-tx", classes="wifi-detail-value")
        with Horizontal(classes="wifi-details-row"):
            yield Label("PHY", classes="wifi-detail-label")
            yield Label("--", id="wifi-phy", classes="wifi-detail-value")
            yield Label("MCS", classes="wifi-detail-label")
            yield Label("--", id="wifi-mcs", classes="wifi-detail-value")
        with Horizontal(classes="wifi-details-row"):
            yield Label("", classes="wifi-detail-label")
            yield Label("", classes="wifi-detail-value")
            yield Label("", classes="wifi-detail-label")
            yield Label("(click for info)", id="wifi-hint", classes="wifi-detail-hint")

    def on_click(self) -> None:
        self.post_message(self.ShowWifiInfo())

    def _format_title(self) -> str:
        if self.subtitle:
            return f"{self.title} [{self.subtitle}]"
        return self.title

    def watch_subtitle(self, subtitle: str) -> None:
        try:
            title_label = self.query_one(".section-title", Label)
            title_label.update(self._format_title())
        except Exception:
            pass

    def update_ping(
        self,
        latency: float | None,
        jitter: float | None = None,
        loss: float | None = None,
    ) -> None:
        ping_row = self.query_one("#ping", CompactMetricRow)
        ping_row.value = latency

        if jitter is not None:
            jitter_row = self.query_one("#jitter", CompactMetricRow)
            jitter_row.value = jitter

        if loss is not None:
            loss_row = self.query_one("#loss", LossMetricRow)
            loss_row.value = loss

    def update_wifi_details(self, details: WifiDetailsData) -> None:
        try:
            channel_label = self.query_one("#wifi-channel", Label)
            channel_label.update(self._format_channel(details.channel))

            rssi_label = self.query_one("#wifi-rssi", Label)
            rssi_label.update(f"{details.rssi} dBm" if details.rssi else "--")
            self._update_rssi_class(rssi_label, details.rssi)

            noise_label = self.query_one("#wifi-noise", Label)
            noise_label.update(f"{details.noise} dBm" if details.noise else "--")

            tx_label = self.query_one("#wifi-tx", Label)
            tx_label.update(f"{details.tx_rate} Mbps" if details.tx_rate else "--")

            phy_label = self.query_one("#wifi-phy", Label)
            phy_label.update(self._format_phy(details.phy_mode))

            mcs_label = self.query_one("#wifi-mcs", Label)
            mcs_label.update(
                str(details.mcs_index) if details.mcs_index is not None else "--"
            )
        except Exception:
            pass

    def _format_channel(self, channel: str | None) -> str:
        if not channel:
            return "--"
        # Extract just the channel number from "100 (5GHz, 80MHz)"
        parts = channel.split(" ", 1)
        return parts[0] if parts else "--"

    def _format_phy(self, phy_mode: str | None) -> str:
        if not phy_mode:
            return "--"
        # Shorten "802.11ac" to "ac", "802.11ax" to "ax", etc.
        if phy_mode.startswith("802.11"):
            return phy_mode[6:]
        return phy_mode

    def _update_rssi_class(self, label: Label, rssi: int | None) -> None:
        label.remove_class("rssi-good", "rssi-warning", "rssi-critical")
        if rssi is None:
            return
        if rssi >= -50:
            label.add_class("rssi-good")
        elif rssi >= -70:
            label.add_class("rssi-warning")
        else:
            label.add_class("rssi-critical")


class DnsSection(Static):
    """Section for DNS metrics."""

    title: reactive[str] = reactive("DNS")
    subtitle: reactive[str] = reactive("")

    def __init__(
        self,
        title: str = "DNS",
        subtitle: str = "",
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.title = title
        self.subtitle = subtitle

    @override
    def compose(self) -> ComposeResult:
        yield Label(self._format_title(), classes="section-title")
        yield CompactMetricRow(label="Lookup", unit="ms", id="lookup")

    def _format_title(self) -> str:
        if self.subtitle:
            return f"{self.title} [{self.subtitle}]"
        return self.title

    def watch_subtitle(self, subtitle: str) -> None:
        try:
            title_label = self.query_one(".section-title", Label)
            title_label.update(self._format_title())
        except Exception:
            pass

    def update_lookup(self, lookup_time: float | None) -> None:
        lookup_row = self.query_one("#lookup", CompactMetricRow)
        lookup_row.value = lookup_time


@dataclass(slots=True, frozen=True)
class TcpConnectionData:
    """Data for a TCP connection (mirrors TcpConnection from collectors)."""

    process: str
    pid: int | None
    local_addr: str
    local_port: str
    remote_addr: str
    remote_port: str
    state: str


class TcpConnectionsModal(ModalScreen[None]):
    """Modal screen showing TCP connection details."""

    BINDINGS = [
        ("escape", "dismiss", "Close"),
        ("q", "dismiss", "Close"),
        ("t", "dismiss", "Close"),
        ("up", "scroll_up", "Scroll Up"),
        ("down", "scroll_down", "Scroll Down"),
        ("k", "scroll_up", "Scroll Up"),
        ("j", "scroll_down", "Scroll Down"),
    ]

    def __init__(
        self,
        connections: list[TcpConnectionData],
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.connections = connections

    @override
    def compose(self) -> ComposeResult:
        with Vertical(id="tcp-modal-container"):
            yield Label(
                "TCP Connections (press q/t/ESC to close)", id="tcp-modal-title"
            )
            with VerticalScroll(id="tcp-modal-scroll"):
                yield DataTable(id="tcp-table")

    def on_mount(self) -> None:
        table = cast(DataTable[str], self.query_one("#tcp-table", DataTable))
        table.add_columns("Process", "PID", "State", "Remote")
        table.cursor_type = "row"
        table.focus()

        for conn in self.connections:
            remote = f"{conn.remote_addr}:{conn.remote_port}"
            pid_str = str(conn.pid) if conn.pid else "-"
            table.add_row(conn.process, pid_str, conn.state, remote)

    @override
    def action_scroll_up(self) -> None:
        table = cast(DataTable[str], self.query_one("#tcp-table", DataTable))
        table.action_cursor_up()

    @override
    def action_scroll_down(self) -> None:
        table = cast(DataTable[str], self.query_one("#tcp-table", DataTable))
        table.action_cursor_down()


class TcpSection(Static):
    """Section for TCP connection counts."""

    class ShowConnections(Message):
        """Message posted when user wants to see connection details."""

        pass

    established: reactive[int] = reactive(0)
    time_wait: reactive[int] = reactive(0)

    @override
    def compose(self) -> ComposeResult:
        yield Label(
            "TCP (click or 't' for details)", classes="section-title tcp-clickable"
        )
        with Horizontal(classes="tcp-row"):
            yield Label("Active:", classes="tcp-label")
            yield Label("--", id="tcp-established", classes="tcp-value")
            yield Label("Wait:", classes="tcp-label")
            yield Label("--", id="tcp-time-wait", classes="tcp-value")

    def on_click(self) -> None:
        self.post_message(self.ShowConnections())

    def watch_established(self, value: int) -> None:
        self._update_display()

    def watch_time_wait(self, value: int) -> None:
        self._update_display()

    def _update_display(self) -> None:
        try:
            est_label = self.query_one("#tcp-established", Label)
            est_label.update(str(self.established))
            wait_label = self.query_one("#tcp-time-wait", Label)
            wait_label.update(str(self.time_wait))
        except Exception:
            pass

    def update_counts(self, established: int, time_wait: int) -> None:
        self.established = established
        self.time_wait = time_wait


class InterfaceRow(Horizontal):
    """A row showing interface name with download/upload speeds."""

    HISTORY_SIZE = 40

    iface_name: reactive[str] = reactive("")
    download_history: reactive[list[float]] = reactive(list)  # type: ignore[assignment]
    upload_history: reactive[list[float]] = reactive(list)  # type: ignore[assignment]

    def __init__(self, iface_name: str = "", **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.iface_name = iface_name

    @override
    def compose(self) -> ComposeResult:
        yield Label(self.iface_name, classes="iface-name")
        yield Label("--", classes="iface-down-value")
        yield Sparkline([], classes="iface-down-spark")
        yield Label("--", classes="iface-up-value")
        yield Sparkline([], classes="iface-up-spark")

    def update_rates(self, down_rate: float, up_rate: float) -> None:
        down_label = self.query_one(".iface-down-value", Label)
        down_label.update(self._format_speed(down_rate))

        up_label = self.query_one(".iface-up-value", Label)
        up_label.update(self._format_speed(up_rate))

        new_down_history = self.download_history[-self.HISTORY_SIZE :] + [down_rate]
        self.download_history = new_down_history

        new_up_history = self.upload_history[-self.HISTORY_SIZE :] + [up_rate]
        self.upload_history = new_up_history

    def watch_download_history(self, history: list[float]) -> None:
        try:
            sparkline = self.query_one(".iface-down-spark", Sparkline)
            sparkline.data = history
        except Exception:
            pass

    def watch_upload_history(self, history: list[float]) -> None:
        try:
            sparkline = self.query_one(".iface-up-spark", Sparkline)
            sparkline.data = history
        except Exception:
            pass

    def _format_speed(self, bytes_per_sec: float) -> str:
        if bytes_per_sec >= 1_000_000:
            return f"{bytes_per_sec / 1_000_000:.1f}M"
        elif bytes_per_sec >= 1_000:
            return f"{bytes_per_sec / 1_000:.0f}K"
        else:
            return f"{bytes_per_sec:.0f}B"


class NetworkSection(Static):
    """Section for network throughput per interface."""

    @override
    def compose(self) -> ComposeResult:
        yield Label("Network", classes="section-title")
        with Horizontal(classes="network-header"):
            yield Label("", classes="net-hdr-name")
            yield Label("Down", classes="net-hdr-label")
            yield Label("", classes="net-hdr-spark")
            yield Label("Up", classes="net-hdr-label")
            yield Label("", classes="net-hdr-spark")

    def ensure_interface(self, iface_name: str) -> InterfaceRow:
        """Ensure an interface row exists, creating if needed."""
        iface_id = f"iface-{iface_name.replace('.', '-')}"
        try:
            row = self.query_one(f"#{iface_id}", InterfaceRow)
            return row
        except Exception:
            row = InterfaceRow(iface_name=iface_name, id=iface_id)
            self.mount(row)
            return row

    def update_interface(
        self,
        iface_name: str,
        down_rate: float,
        up_rate: float,
    ) -> None:
        row = self.ensure_interface(iface_name)
        row.update_rates(down_rate=down_rate, up_rate=up_rate)


class AddressRow(Horizontal):
    """A row showing a label and IP address."""

    @override
    def compose(self) -> ComposeResult:
        yield Label("", classes="addr-label")
        yield Label("--", classes="addr-value")


class AddressesSection(Static):
    """Section showing local IP addresses (WiFi + wired)."""

    @override
    def compose(self) -> ComposeResult:
        yield Label("Addresses", classes="section-title")

    def update_addresses(
        self,
        wifi_ip: str | None,
        wired_ips: list[tuple[str, str]],
    ) -> None:
        """Update the displayed addresses.

        Args:
            wifi_ip: WiFi interface IP (en0), or None if not connected.
            wired_ips: List of (port_name, ip) for active wired interfaces.
        """
        entries: list[tuple[str, str, str]] = []  # (id, label, ip)
        if wifi_ip:
            entries.append(("addr-wifi", "WiFi", wifi_ip))
        for i, (port_name, ip) in enumerate(wired_ips):
            entries.append((f"addr-wired-{i}", port_name, ip))

        wanted_ids = {e[0] for e in entries}

        # Remove rows that are no longer needed
        for row in self.query(AddressRow):
            if row.id not in wanted_ids:
                row.remove()

        # Create or update rows
        for row_id, label, ip in entries:
            row = self._ensure_row(row_id)
            row.query_one(".addr-label", Label).update(label)
            row.query_one(".addr-value", Label).update(ip)

    def _ensure_row(self, row_id: str) -> AddressRow:
        try:
            return self.query_one(f"#{row_id}", AddressRow)
        except Exception:
            row = AddressRow(id=row_id)
            self.mount(row)
            return row


class ProviderRow(Horizontal):
    """A row showing provider status and timing metrics."""

    provider_name: reactive[str] = reactive("")
    is_online: reactive[bool] = reactive(False)
    dns_ms: reactive[float | None] = reactive(None)
    connect_ms: reactive[float | None] = reactive(None)
    total_ms: reactive[float | None] = reactive(None)

    def __init__(self, provider_name: str = "", **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.provider_name = provider_name

    @override
    def compose(self) -> ComposeResult:
        yield Label(self.provider_name, classes="prov-name")
        yield Label("--", classes="prov-status")
        yield Label("--", classes="prov-dns")
        yield Label("--", classes="prov-conn")
        yield Label("--", classes="prov-total")

    def update_metrics(
        self,
        is_online: bool,
        dns_ms: float | None,
        connect_ms: float | None,
        total_ms: float | None,
    ) -> None:
        self.is_online = is_online
        self.dns_ms = dns_ms
        self.connect_ms = connect_ms
        self.total_ms = total_ms

        status_label = self.query_one(".prov-status", Label)
        if is_online:
            status_label.update("OK")
            status_label.remove_class("offline")
            status_label.add_class("online")
        else:
            status_label.update("--")
            status_label.remove_class("online")
            status_label.add_class("offline")

        # For ping-only providers (no captive portal), show "-" for DNS/Conn
        is_ping_only = dns_ms is None and connect_ms is None and total_ms is not None

        dns_label = self.query_one(".prov-dns", Label)
        dns_label.update("-" if is_ping_only else self._fmt_ms(dns_ms))

        conn_label = self.query_one(".prov-conn", Label)
        conn_label.update("-" if is_ping_only else self._fmt_ms(connect_ms))

        total_label = self.query_one(".prov-total", Label)
        total_label.update(self._fmt_ms(total_ms))

    def _fmt_ms(self, val: float | None) -> str:
        if val is None:
            return "--"
        return f"{val:.0f}"


class ProvidersSection(Static):
    """Section showing all provider metrics."""

    @override
    def compose(self) -> ComposeResult:
        yield Label("Providers", classes="section-title")
        with Horizontal(classes="prov-header"):
            yield Label("", classes="prov-hdr-name")
            yield Label("", classes="prov-hdr-status")
            yield Label("DNS", classes="prov-hdr-metric")
            yield Label("Conn", classes="prov-hdr-metric")
            yield Label("Total", classes="prov-hdr-metric")

    def ensure_provider(self, provider_name: str) -> ProviderRow:
        """Ensure a provider row exists, creating if needed."""
        prov_id = f"prov-{provider_name.lower()}"
        try:
            row = self.query_one(f"#{prov_id}", ProviderRow)
            return row
        except Exception:
            row = ProviderRow(provider_name=provider_name, id=prov_id)
            self.mount(row)
            return row

    def update_provider(
        self,
        provider_name: str,
        is_online: bool,
        dns_ms: float | None,
        connect_ms: float | None,
        total_ms: float | None,
    ) -> None:
        row = self.ensure_provider(provider_name)
        row.update_metrics(
            is_online=is_online,
            dns_ms=dns_ms,
            connect_ms=connect_ms,
            total_ms=total_ms,
        )


class WifiHeader(Static):
    """Header showing WiFi network name and band."""

    ssid: reactive[str] = reactive("--")
    band: reactive[str] = reactive("")

    @override
    def compose(self) -> ComposeResult:
        yield Label(self._format_display(), classes="wifi-info")

    def watch_ssid(self, value: str) -> None:
        self._update_display()

    def watch_band(self, value: str) -> None:
        self._update_display()

    def _format_display(self) -> str:
        if self.band:
            return f"{self.ssid} [{self.band}]"
        return self.ssid

    def _update_display(self) -> None:
        try:
            info_label = self.query_one(".wifi-info", Label)
            info_label.update(self._format_display())
        except Exception:
            pass

    def update_info(self, ssid: str | None, band: str | None) -> None:
        self.ssid = ssid or "--"
        self.band = band or ""


class SpeedTestModal(ModalScreen[None]):
    """Modal for running and displaying speed test with bufferbloat detection."""

    BINDINGS = [
        ("escape", "cancel_or_dismiss", "Close"),
        ("s", "cancel_or_dismiss", "Close"),
    ]

    SPARKLINE_SIZE = 40

    phase_text: reactive[str] = reactive("Initializing...")
    progress_pct: reactive[float] = reactive(0.0)
    test_running: reactive[bool] = reactive(True)

    def __init__(self, *, store: MetricStore, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.store = store
        self._download_history: list[float] = []
        self._upload_history: list[float] = []
        self._ping_history: list[float] = []

    @override
    def compose(self) -> ComposeResult:
        with Vertical(id="speed-modal-container"):
            yield Label("Speed Test", id="speed-modal-title")
            yield Label("Initializing...", id="speed-phase")
            yield ProgressBar(id="speed-progress", total=100, show_eta=False)
            with Horizontal(classes="speed-result-row"):
                yield Label("Download", classes="speed-label")
                yield Label("--", id="speed-download", classes="speed-value")
                yield Sparkline([], id="speed-dl-spark", classes="speed-sparkline")
            with Horizontal(classes="speed-result-row"):
                yield Label("Upload", classes="speed-label")
                yield Label("--", id="speed-upload", classes="speed-value")
                yield Sparkline([], id="speed-ul-spark", classes="speed-sparkline")
            with Horizontal(classes="speed-result-row"):
                yield Label("Idle Ping", classes="speed-label")
                yield Label("--", id="speed-idle-ping", classes="speed-value")
            with Horizontal(classes="speed-result-row"):
                yield Label("Loaded Ping", classes="speed-label")
                yield Label("--", id="speed-loaded-ping", classes="speed-value")
                yield Sparkline([], id="speed-ping-spark", classes="speed-sparkline")
            with Horizontal(classes="speed-result-row"):
                yield Label("Bufferbloat", classes="speed-label")
                yield Label("--", id="speed-bloat", classes="speed-value")
                yield Label("", id="speed-grade", classes="speed-grade")
            yield Static("", id="speed-history")

    def on_mount(self) -> None:
        self.run_worker(self._run_test(), exclusive=True, name="speed-test")

    def watch_phase_text(self, value: str) -> None:
        try:
            self.query_one("#speed-phase", Label).update(value)
        except Exception:
            pass

    def watch_progress_pct(self, value: float) -> None:
        try:
            self.query_one("#speed-progress", ProgressBar).update(progress=value)
        except Exception:
            pass

    def _update_live(self, progress: SpeedTestProgress) -> None:
        """Update the modal with live speed test data."""
        self.phase_text = progress.phase
        self.progress_pct = progress.progress_pct

        if progress.download_mbps > 0:
            dl_label = self.query_one("#speed-download", Label)
            dl_label.update(f"{progress.download_mbps:.1f} Mbps")
            self._download_history.append(progress.download_mbps)
            dl_spark = self.query_one("#speed-dl-spark", Sparkline)
            dl_spark.data = self._download_history[-self.SPARKLINE_SIZE :]

        if progress.upload_mbps > 0:
            ul_label = self.query_one("#speed-upload", Label)
            ul_label.update(f"{progress.upload_mbps:.1f} Mbps")
            self._upload_history.append(progress.upload_mbps)
            ul_spark = self.query_one("#speed-ul-spark", Sparkline)
            ul_spark.data = self._upload_history[-self.SPARKLINE_SIZE :]

        if progress.latest_ping_ms is not None:
            ping_label = self.query_one("#speed-loaded-ping", Label)
            ping_label.update(f"{progress.latest_ping_ms:.1f} ms")
            self._ping_history.append(progress.latest_ping_ms)
            ping_spark = self.query_one("#speed-ping-spark", Sparkline)
            ping_spark.data = self._ping_history[-self.SPARKLINE_SIZE :]

    async def _run_test(self) -> None:
        from constats.collectors import run_speed_test

        try:
            result = await run_speed_test(
                ping_target="1.1.1.1",
                on_progress=self._update_live,
            )
            self._display_results(result=result)
            self._store_result(result=result)
            self._display_history()
        except ConnectionError as exc:
            self.phase_text = str(exc)
        except Exception as exc:
            self.phase_text = f"Error: {exc}"
        finally:
            self.test_running = False

    def _display_results(self, *, result: SpeedTestResult) -> None:
        self.phase_text = "Complete (press ESC/s to close)"

        download_label = self.query_one("#speed-download", Label)
        download_label.update(f"{result.download.speed_mbps:.1f} Mbps")

        upload_label = self.query_one("#speed-upload", Label)
        upload_label.update(f"{result.upload.speed_mbps:.1f} Mbps")

        idle_label = self.query_one("#speed-idle-ping", Label)
        idle_label.update(f"{result.idle_latency_ms:.1f} ms")

        loaded_label = self.query_one("#speed-loaded-ping", Label)
        loaded_label.update(f"{result.loaded_latency_ms:.1f} ms")

        bloat_label = self.query_one("#speed-bloat", Label)
        sign = "+" if result.bufferbloat_ms >= 0 else ""
        bloat_label.update(f"{sign}{result.bufferbloat_ms:.1f} ms")

        grade_label = self.query_one("#speed-grade", Label)
        grade_label.update(f"Grade: {result.bufferbloat_grade.value}")
        grade_class = f"grade-{result.bufferbloat_grade.value.lower()}"
        grade_label.add_class(grade_class)

    def _store_result(self, *, result: SpeedTestResult) -> None:
        self.store.insert(
            metric_type="speed_test",
            data={
                "idle_latency_ms": result.idle_latency_ms,
                "download_mbps": result.download.speed_mbps,
                "upload_mbps": result.upload.speed_mbps,
                "loaded_latency_ms": result.loaded_latency_ms,
                "bufferbloat_ms": result.bufferbloat_ms,
                "bufferbloat_grade": result.bufferbloat_grade.value,
            },
        )

    def _display_history(self) -> None:
        history = self.store.get_speed_test_history(limit=5)
        if len(history) < 2:
            return

        lines = ["\nHistory:"]
        # Skip the last entry (it's the one we just added)
        for entry in history[:-1]:
            down = entry.get("download_mbps", 0)
            up = entry.get("upload_mbps", 0)
            bloat = entry.get("bufferbloat_ms", 0)
            grade = entry.get("bufferbloat_grade", "?")
            sign = "+" if bloat >= 0 else ""
            lines.append(f"  dl:{down:.0f} ul:{up:.0f}  {sign}{bloat:.0f}ms  {grade}")

        history_widget = self.query_one("#speed-history", Static)
        history_widget.update("\n".join(lines))

    def action_cancel_or_dismiss(self) -> None:
        if self.test_running:
            self.workers.cancel_all()
            self.test_running = False
            self.phase_text = "Cancelled"
        else:
            self.dismiss(None)


class LeftColumn(Vertical):
    """Left column container for responsive layout."""

    pass


class RightColumn(Vertical):
    """Right column container for responsive layout."""

    pass
