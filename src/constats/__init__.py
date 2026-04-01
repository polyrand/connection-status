"""Network status monitoring dashboard."""

import argparse
import sys

from constats.collectors import PROVIDERS


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Terminal-based network monitoring dashboard",
    )
    parser.add_argument(
        "--dns-hostname",
        type=str,
        default="google.com",
        help="Hostname for DNS test. Default: %(default)s",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=1.0,
        help="Collection interval in seconds. Default: %(default)s",
    )
    parser.add_argument(
        "--list-providers",
        action="store_true",
        help="List available internet providers and exit.",
    )
    return parser.parse_args()


def list_providers() -> None:
    """Print available providers."""
    print("Monitored internet providers:")
    print()
    for _, info in PROVIDERS.items():
        url_info = f" ({info.captive_portal_url})" if info.captive_portal_url else ""
        print(f"  {info.name:<12} -> {info.ping_target}{url_info}")


def main() -> int:
    args = parse_args()

    if args.list_providers:
        list_providers()
        return 0

    from constats.app import run_app

    run_app(
        dns_hostname=args.dns_hostname,
        interval=args.interval,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
