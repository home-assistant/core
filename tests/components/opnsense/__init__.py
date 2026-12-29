"""Tests for the opnsense component."""

from aiopnsense import OPNsenseClient


def make_arp_table(*rows: dict[str, str]) -> OPNsenseClient.ArpNdpTable:
    """Build the client response for tests that consume raw ARP rows."""
    return OPNsenseClient.ArpNdpTable(entries=(), unparsed_row_count=0, raw_rows=rows)
