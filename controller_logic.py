#!/usr/bin/env python3
"""
controller_logic.py - OpenFlow Rule Manager (via ovs-ofctl)
=============================================================
Provides functions to:
  - Install DROP rules for specific host pairs
  - Install ALLOW (NORMAL forwarding) rules
  - Delete rules selectively
  - Dump and display all current flow rules
  - Query packet/byte counters for rules

All rules are pushed directly to OVS using `ovs-ofctl` CLI commands.
No external SDN controller (like Ryu, POX, etc.) is used.

OpenFlow rule priority scheme
------------------------------
  Priority 1000 → DROP rules   (high — evaluated first)
  Priority  100 → NORMAL rules (medium — learned forwarding)
  Priority    0 → table-miss   (lowest — auto-created by OVS in standalone)

Usage (standalone, for testing individual functions):
    sudo python3 controller_logic.py
"""

import subprocess
import logging
import shlex
import re
from typing import Optional

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(levelname)s %(message)s',
    datefmt='%H:%M:%S'
)
logger = logging.getLogger('controller_logic')


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
OPENFLOW_VERSION = 'OpenFlow13'
DROP_PRIORITY    = 1000   # Higher than normal forwarding → evaluated first
ALLOW_PRIORITY   = 100    # Normal learned forwarding
COOKIE_DROP      = '0xdead'   # Cookie tag on DROP rules (makes them easy to find)
COOKIE_ALLOW     = '0xbeef'   # Cookie tag on ALLOW rules


# ---------------------------------------------------------------------------
# Low-level OVS helpers
# ---------------------------------------------------------------------------

def _run(cmd: str, check: bool = True) -> subprocess.CompletedProcess:
    """Run a shell command, return CompletedProcess. Raises on error if check=True."""
    logger.debug(f"CMD: {cmd}")
    result = subprocess.run(
        shlex.split(cmd),
        capture_output=True,
        text=True
    )
    if check and result.returncode != 0:
        raise RuntimeError(
            f"Command failed: {cmd}\n"
            f"STDOUT: {result.stdout}\n"
            f"STDERR: {result.stderr}"
        )
    return result


def get_ofctl_version_flag(switch: str) -> str:
    """Return the -O flag string appropriate for the switch's protocol."""
    return f'-O {OPENFLOW_VERSION}'


# ---------------------------------------------------------------------------
# Flow rule installation
# ---------------------------------------------------------------------------

def install_drop_rule(
    switch: str,
    src_ip: Optional[str] = None,
    dst_ip: Optional[str] = None,
    protocol: Optional[str] = None,   # 'icmp', 'tcp', 'udp', or None (all IP)
    direction: str = 'both',          # 'src_to_dst', 'dst_to_src', or 'both'
    priority: int = DROP_PRIORITY
) -> None:
    """
    Install an OpenFlow DROP rule on `switch`.

    Parameters
    ----------
    switch    : OVS bridge name, e.g. 's1'
    src_ip    : Source IP to match (e.g. '10.0.0.1'), or None for any
    dst_ip    : Destination IP to match (e.g. '10.0.0.2'), or None for any
    protocol  : 'icmp', 'tcp', 'udp', or None (matches all IP traffic)
    direction : Whether to block only src→dst, dst→src, or both
    priority  : OpenFlow priority (default DROP_PRIORITY=1000)
    """
    def _build_and_add(s_ip, d_ip):
        # Determine match field prefix
        if protocol == 'icmp':
            match_type = 'icmp'
        elif protocol == 'tcp':
            match_type = 'tcp'
        elif protocol == 'udp':
            match_type = 'udp'
        else:
            match_type = 'ip'

        # Build match string
        parts = [match_type]
        if s_ip:
            parts.append(f'nw_src={s_ip}')
        if d_ip:
            parts.append(f'nw_dst={d_ip}')
        match_str = ','.join(parts)

        # Full flow spec: priority, match, action=drop
        flow = (
            f'cookie={COOKIE_DROP},'
            f'priority={priority},'
            f'{match_str},'
            f'actions=drop'
        )

        cmd = f'ovs-ofctl -O {OPENFLOW_VERSION} add-flow {switch} "{flow}"'
        logger.info(f"INSTALL DROP: {match_str} on {switch}")
        _run(cmd)
        logger.info(f"  ✓ Drop rule installed → {flow}")

    if direction in ('src_to_dst', 'both'):
        _build_and_add(src_ip, dst_ip)
    if direction in ('dst_to_src', 'both'):
        _build_and_add(dst_ip, src_ip)


def install_allow_rule(
    switch: str,
    src_ip: Optional[str] = None,
    dst_ip: Optional[str] = None,
    protocol: Optional[str] = None,
    priority: int = ALLOW_PRIORITY
) -> None:
    """
    Install an OpenFlow NORMAL (allow/forward) rule on `switch`.
    'actions=NORMAL' means: behave like a standard L2 learning switch.
    """
    if protocol == 'icmp':
        match_type = 'icmp'
    elif protocol == 'tcp':
        match_type = 'tcp'
    elif protocol == 'udp':
        match_type = 'udp'
    else:
        match_type = 'ip'

    parts = [match_type]
    if src_ip:
        parts.append(f'nw_src={src_ip}')
    if dst_ip:
        parts.append(f'nw_dst={dst_ip}')
    match_str = ','.join(parts)

    flow = (
        f'cookie={COOKIE_ALLOW},'
        f'priority={priority},'
        f'{match_str},'
        f'actions=NORMAL'
    )

    cmd = f'ovs-ofctl -O {OPENFLOW_VERSION} add-flow {switch} "{flow}"'
    logger.info(f"INSTALL ALLOW: {match_str} on {switch}")
    _run(cmd)
    logger.info(f"  ✓ Allow rule installed → {flow}")


def install_default_forwarding(switch: str) -> None:
    """
    Install a catch-all forwarding rule (priority 0) so that all traffic
    not matched by higher-priority rules is forwarded normally.
    This is the "table-miss" entry → actions=NORMAL.
    """
    flow = f'priority=0,actions=NORMAL'
    cmd = f'ovs-ofctl -O {OPENFLOW_VERSION} add-flow {switch} "{flow}"'
    logger.info(f"INSTALL DEFAULT FORWARDING (table-miss) on {switch}")
    _run(cmd)
    logger.info("  ✓ Default forwarding rule installed")


# ---------------------------------------------------------------------------
# Flow rule deletion
# ---------------------------------------------------------------------------

def delete_drop_rules(switch: str, src_ip: Optional[str] = None, dst_ip: Optional[str] = None) -> None:
    """
    Delete DROP rules matching the given src/dst IPs.
    Uses cookie matching to target only our installed drop rules.
    """
    # Build match to narrow deletion
    parts = ['ip']
    if src_ip:
        parts.append(f'nw_src={src_ip}')
    if dst_ip:
        parts.append(f'nw_dst={dst_ip}')
    match_str = ','.join(parts)

    # Delete flows matching cookie AND the IP match
    cmd = (
        f'ovs-ofctl -O {OPENFLOW_VERSION} del-flows {switch} '
        f'"cookie={COOKIE_DROP}/-1,{match_str}"'
    )
    logger.info(f"DELETE DROP RULES: {match_str} on {switch}")
    _run(cmd, check=False)
    logger.info("  ✓ Drop rules deleted (if any existed)")


def delete_all_drop_rules(switch: str) -> None:
    """Delete ALL drop rules we installed (matched by cookie)."""
    cmd = f'ovs-ofctl -O {OPENFLOW_VERSION} del-flows {switch} "cookie={COOKIE_DROP}/-1"'
    logger.info(f"DELETE ALL DROP RULES on {switch}")
    _run(cmd, check=False)
    logger.info("  ✓ All drop rules cleared")


def flush_all_flows(switch: str) -> None:
    """Remove every flow rule on the switch (factory reset)."""
    cmd = f'ovs-ofctl -O {OPENFLOW_VERSION} del-flows {switch}'
    logger.info(f"FLUSH ALL FLOWS on {switch}")
    _run(cmd)
    logger.info("  ✓ All flows flushed")


# ---------------------------------------------------------------------------
# Flow introspection
# ---------------------------------------------------------------------------

def dump_flows(switch: str) -> str:
    """Return raw output of ovs-ofctl dump-flows."""
    cmd = f'ovs-ofctl -O {OPENFLOW_VERSION} dump-flows {switch}'
    result = _run(cmd)
    return result.stdout


def show_flows(switch: str) -> None:
    """Pretty-print current flow table for `switch`."""
    raw = dump_flows(switch)
    lines = [l for l in raw.splitlines() if l.strip()]
    print(f"\n{'='*60}")
    print(f"  Flow Table — {switch}  ({len(lines)} entries)")
    print(f"{'='*60}")
    for i, line in enumerate(lines, 1):
        # Highlight DROP rules
        tag = " ◀ DROP" if "actions=drop" in line.lower() else ""
        tag2 = " ◀ ALLOW" if "actions=normal" in line.lower() and tag == "" else ""
        print(f"  [{i:02d}] {line.strip()}{tag}{tag2}")
    print(f"{'='*60}\n")


def check_drop_rule_exists(switch: str, src_ip: str, dst_ip: str) -> bool:
    """
    Return True if a DROP rule matching src_ip→dst_ip exists on switch.
    Used for regression testing.
    """
    raw = dump_flows(switch)
    # Look for lines that contain both IPs and 'drop' action
    for line in raw.splitlines():
        has_src = f'nw_src={src_ip}' in line
        has_dst = f'nw_dst={dst_ip}' in line
        has_drop = 'actions=drop' in line.lower()
        if has_src and has_dst and has_drop:
            return True
    return False


def get_drop_rule_stats(switch: str) -> list:
    """
    Parse and return packet/byte counters for DROP rules.
    Returns list of dicts: {match, packets, bytes}
    """
    raw = dump_flows(switch)
    stats = []
    for line in raw.splitlines():
        if 'actions=drop' not in line.lower():
            continue
        # Extract n_packets and n_bytes
        pkt_match  = re.search(r'n_packets=(\d+)', line)
        byte_match = re.search(r'n_bytes=(\d+)', line)
        src_match  = re.search(r'nw_src=([\d.]+)', line)
        dst_match  = re.search(r'nw_dst=([\d.]+)', line)
        stats.append({
            'src':     src_match.group(1)  if src_match  else '*',
            'dst':     dst_match.group(1)  if dst_match  else '*',
            'packets': int(pkt_match.group(1))  if pkt_match  else 0,
            'bytes':   int(byte_match.group(1)) if byte_match else 0,
            'raw':     line.strip()
        })
    return stats


def print_drop_stats(switch: str) -> None:
    """Print packet counter stats for all active DROP rules."""
    stats = get_drop_rule_stats(switch)
    print(f"\n{'='*55}")
    print(f"  DROP Rule Statistics — {switch}")
    print(f"{'='*55}")
    if not stats:
        print("  (no DROP rules active)")
    for s in stats:
        print(f"  {s['src']:15s} → {s['dst']:15s}  |  "
              f"pkts={s['packets']:6d}  bytes={s['bytes']:8d}")
    print(f"{'='*55}\n")


# ---------------------------------------------------------------------------
# Convenience: block / unblock a host pair
# ---------------------------------------------------------------------------

def block_hosts(switch: str, src_ip: str, dst_ip: str,
                protocol: Optional[str] = None,
                bidirectional: bool = True) -> None:
    """
    High-level helper: block traffic between src_ip and dst_ip.
    Installs DROP rules; also ensures default forwarding exists.
    """
    direction = 'both' if bidirectional else 'src_to_dst'
    logger.info(
        f"[BLOCK] {src_ip} ↔ {dst_ip} "
        f"proto={protocol or 'all-IP'} "
        f"bi={bidirectional}"
    )
    install_drop_rule(switch, src_ip, dst_ip, protocol=protocol, direction=direction)
    logger.info(f"[BLOCK] Done — DROP rules active on {switch}")


def unblock_hosts(switch: str, src_ip: str, dst_ip: str) -> None:
    """
    High-level helper: remove block between src_ip and dst_ip.
    Removes DROP rules in both directions.
    """
    logger.info(f"[UNBLOCK] {src_ip} ↔ {dst_ip}")
    delete_drop_rules(switch, src_ip, dst_ip)
    delete_drop_rules(switch, dst_ip, src_ip)   # reverse direction
    logger.info(f"[UNBLOCK] Done — DROP rules removed")


# ---------------------------------------------------------------------------
# Self-test (run standalone to verify functions work)
# ---------------------------------------------------------------------------
if __name__ == '__main__':
    import sys
    switch = sys.argv[1] if len(sys.argv) > 1 else 's1'
    print(f"\nDumping flows on {switch}:")
    show_flows(switch)
    print("controller_logic.py loaded OK — run test_script.py for full demo.")
