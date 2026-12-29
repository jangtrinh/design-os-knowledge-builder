"""Public-URL guard preventing SSRF to private, loopback, or reserved networks.

Standard library only. Tests with a local loopback HTTPServer opt in through
the internal module attribute `_ALLOW_PRIVATE_HOSTS` (never exposed as a CLI
flag).
"""

import ipaddress
import socket
import urllib.parse

_ALLOW_PRIVATE_HOSTS = False
_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def _is_non_public(ip_obj):
    if ip_obj.version == 6 and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    if ip_obj.version == 4 and ip_obj in _CGNAT:
        return True
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_public_url(url):
    """Raise ValueError unless `url` is http(s) and every resolved IP is public."""
    if not isinstance(url, str):
        raise ValueError(f"invalid url: {url!r}")
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"url must use http or https with a host: {url}")
    port = parsed.port
    if port is None:
        port = 443 if scheme == "https" else 80
    if _ALLOW_PRIVATE_HOSTS:
        return url
    host = parsed.hostname
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"could not resolve host {host}: {exc}") from exc
    if not infos:
        raise ValueError(f"could not resolve host {host}: no address records")
    for _family, _type, _proto, _canonname, sockaddr in infos:
        raw_ip = sockaddr[0].split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise ValueError(f"invalid resolved address {raw_ip!r} for {host}") from exc
        if _is_non_public(ip_obj):
            raise ValueError(f"refusing non-public address {raw_ip} for host {host}")
    return url
