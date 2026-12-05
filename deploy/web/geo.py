"""IPv4/IPv6 regional IP lookup helpers backed by APNIC delegation tables."""
import bisect
import ipaddress
from pathlib import Path


def china_networks(apnic_path: Path):
    for line in apnic_path.read_text(encoding="utf-8").splitlines():
        fields = line.split("|")
        if len(fields) < 7 or fields[1] != "CN" or fields[6] not in {"allocated", "assigned"}:
            continue
        _, _, kind, start, size, *_ = fields
        if kind == "ipv4":
            first = ipaddress.IPv4Address(start)
            yield from ipaddress.summarize_address_range(first, first + int(size) - 1)
        if kind == "ipv6":
            yield ipaddress.IPv6Network(f"{start}/{size}")


def build_ip_ranges(networks):
    by_version = {4: [], 6: []}
    for net in networks:
        by_version[net.version].append((int(net.network_address), int(net.broadcast_address)))
    result = {}
    for version, spans in by_version.items():
        spans.sort()
        merged = []
        for start, end in spans:
            if merged and start <= merged[-1][1] + 1:
                if end > merged[-1][1]:
                    merged[-1] = (merged[-1][0], end)
            else:
                merged.append((start, end))
        result[version] = (tuple(s for s, _ in merged), tuple(e for _, e in merged))
    return result


def is_ip_in_ranges(addr, ip_ranges):
    starts, ends = ip_ranges[addr.version]
    value = int(addr)
    idx = bisect.bisect_right(starts, value) - 1
    return idx >= 0 and value <= ends[idx]
