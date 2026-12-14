from __future__ import annotations

import ipaddress

from app.api.deps import resolve_client_ip

TRUSTED = (ipaddress.ip_network("10.0.0.0/24"),)
UNTRUSTED = (ipaddress.ip_network("172.16.0.0/12"),)


def test_forwarded_for_is_ignored_without_trusted_proxies() -> None:
    assert resolve_client_ip("10.0.0.1", "203.0.113.9", ()) == "10.0.0.1"


def test_forwarded_for_is_ignored_for_untrusted_peer() -> None:
    assert resolve_client_ip("198.51.100.4", "203.0.113.9", UNTRUSTED) == "198.51.100.4"


def test_trusted_peer_uses_forwarded_client() -> None:
    assert resolve_client_ip("10.0.0.1", "203.0.113.9", TRUSTED) == "203.0.113.9"


def test_spoofed_left_hand_value_cannot_override_rightmost_client() -> None:
    # The left value is attacker-supplied; the rightmost untrusted address wins.
    forwarded = "1.2.3.4, 203.0.113.9"
    assert resolve_client_ip("10.0.0.1", forwarded, TRUSTED) == "203.0.113.9"


def test_chained_trusted_proxies_are_walked_right_to_left() -> None:
    forwarded = "198.51.100.7, 10.0.0.2"
    assert resolve_client_ip("10.0.0.1", forwarded, TRUSTED) == "198.51.100.7"


def test_ipv6_peer_with_port_is_normalized() -> None:
    assert resolve_client_ip("[2001:db8::1]:443", None, ()) == "[2001:db8::1]:443"


def test_ipv4_mapped_ipv6_peer_is_trusted_as_ipv4() -> None:
    networks = (ipaddress.ip_network("10.0.0.0/24"),)
    assert resolve_client_ip("::ffff:10.0.0.5", "203.0.113.9", networks) == "203.0.113.9"


def test_invalid_forwarded_entry_stops_the_walk() -> None:
    assert resolve_client_ip("10.0.0.1", "203.0.113.9, bad-value", TRUSTED) == "10.0.0.1"
