#!/usr/bin/env python3
"""
test_script.py - Full Packet Drop Simulator Test Suite
=======================================================
Orchestrates the complete demo:
  1. Start Mininet topology (3 hosts + 1 switch)
  2. Baseline connectivity test (all hosts can ping each other)
  3. Install DROP rule: h1 → h2
  4. Verify h1 cannot reach h2, but h1↔h3 and h2↔h3 still work
  5. Print flow table & drop-rule stats
  6. Regression test: confirm rules persist
  7. Unblock and verify restored connectivity
  8. Optional protocol-specific test (ICMP-only block)

Run:
    sudo python3 test_script.py [OPTIONS]

Options:
    --src-ip    <IP>      Source IP to block   (default: 10.0.0.1)
    --dst-ip    <IP>      Dest IP to block     (default: 10.0.0.2)
    --protocol  <proto>   icmp|tcp|udp|all     (default: all)
    --no-unblock          Leave drop rules in place at the end
    --cli                 Drop into Mininet CLI after tests
    --count     <N>       Ping count per test  (default: 5)

Requires root (sudo).
"""

import argparse
import logging
import sys
import time

# ---------------------------------------------------------------------------
# Setup logging before importing Mininet (which also logs)
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(levelname)s  %(message)s',
    datefmt='%H:%M:%S'
)
logger = logging.getLogger('test_script')

# Silence noisy Mininet loggers
import mininet.log as mn_log
mn_log.setLogLevel('warning')

from mininet.net import Mininet
from mininet.node import OVSSwitch, Host
from mininet.link import TCLink
from mininet.cli import CLI

import subprocess, shlex

# Our modules
from topology import create_topology, configure_switch_standalone
from controller_logic import (
    install_default_forwarding,
    block_hosts,
    unblock_hosts,
    install_drop_rule,
    delete_all_drop_rules,
    check_drop_rule_exists,
    show_flows,
    print_drop_stats,
    flush_all_flows,
    get_drop_rule_stats,
)

# ---------------------------------------------------------------------------
# ANSI colours for readability
# ---------------------------------------------------------------------------
GREEN  = '\033[92m'
RED    = '\033[91m'
YELLOW = '\033[93m'
CYAN   = '\033[96m'
BOLD   = '\033[1m'
RESET  = '\033[0m'

def ok(msg):   print(f"  {GREEN}✓  {msg}{RESET}")
def fail(msg): print(f"  {RED}✗  {msg}{RESET}")
def info(msg): print(f"  {CYAN}»  {msg}{RESET}")
def header(msg):
    bar = '═' * 60
    print(f"\n{BOLD}{CYAN}{bar}")
    print(f"  {msg}")
    print(f"{bar}{RESET}")


# ---------------------------------------------------------------------------
# Measurement helpers
# ---------------------------------------------------------------------------

def ping_test(src_host, dst_host, count: int = 5, timeout: int = 1) -> dict:
    """
    Run ping from src_host to dst_host.
    Returns dict: {sent, received, loss_pct, avg_rtt_ms}
    """
    dst_ip = dst_host.IP()
    cmd = f'ping -c {count} -W {timeout} {dst_ip}'
    output = src_host.cmd(cmd)

    # Parse: X packets transmitted, Y received, Z% packet loss
    import re
    loss_pct = 100.0
    sent = count
    received = 0
    avg_rtt  = None

    m = re.search(r'(\d+) packets transmitted, (\d+) received', output)
    if m:
        sent     = int(m.group(1))
        received = int(m.group(2))
        loss_pct = round((sent - received) / sent * 100, 1) if sent else 100.0

    m_rtt = re.search(r'rtt .* = [\d.]+/([\d.]+)/', output)
    if m_rtt:
        avg_rtt = float(m_rtt.group(1))

    return {
        'src':       src_host.name,
        'dst':       dst_host.name,
        'dst_ip':    dst_ip,
        'sent':      sent,
        'received':  received,
        'loss_pct':  loss_pct,
        'avg_rtt':   avg_rtt,
        'raw':       output
    }


def print_ping_result(r: dict, expect_drop: bool = False) -> bool:
    """
    Print a formatted ping result row.
    Returns True if the result matches expectation.
    """
    rtt_str = f"{r['avg_rtt']:.2f} ms" if r['avg_rtt'] else "N/A"
    status  = f"loss={r['loss_pct']}%  rtt={rtt_str}"

    if expect_drop:
        # We WANT 100% loss
        passed = (r['loss_pct'] == 100.0)
        if passed:
            ok(f"{r['src']:4s} → {r['dst']:4s} ({r['dst_ip']})  DROP confirmed  {status}")
        else:
            fail(f"{r['src']:4s} → {r['dst']:4s} ({r['dst_ip']})  expected DROP, got  {status}")
    else:
        # We WANT 0% loss
        passed = (r['loss_pct'] == 0.0)
        if passed:
            ok(f"{r['src']:4s} → {r['dst']:4s} ({r['dst_ip']})  PASS  {status}")
        else:
            fail(f"{r['src']:4s} → {r['dst']:4s} ({r['dst_ip']})  expected PASS, got  {status}")

    return passed


def run_connectivity_matrix(hosts: list, count: int, expect_drop_pairs: set = None) -> dict:
    """
    Run ping between all host pairs and report results.
    expect_drop_pairs: set of (src_name, dst_name) that should be dropped.
    Returns {(src, dst): passed}
    """
    if expect_drop_pairs is None:
        expect_drop_pairs = set()
    results = {}
    for i, src in enumerate(hosts):
        for j, dst in enumerate(hosts):
            if i == j:
                continue
            key = (src.name, dst.name)
            expect_drop = key in expect_drop_pairs
            r = ping_test(src, dst, count=count)
            passed = print_ping_result(r, expect_drop=expect_drop)
            results[key] = passed
    return results


# ---------------------------------------------------------------------------
# Test phases
# ---------------------------------------------------------------------------

def phase_baseline(net, hosts, count):
    """Phase 1: Verify all hosts can reach each other."""
    header("PHASE 1 — Baseline Connectivity (no drop rules)")
    info("All hosts should be able to ping each other.")
    results = run_connectivity_matrix(hosts, count=count)
    all_ok = all(results.values())
    if all_ok:
        ok("Baseline PASSED — all host pairs communicating normally")
    else:
        fail("Baseline FAILED — some pairs unreachable even before drop rules!")
        info("Check OVS/Mininet setup. Continuing anyway…")
    return all_ok


def phase_install_drop(switch_name, src_ip, dst_ip, protocol):
    """Phase 2: Install DROP rule."""
    header(f"PHASE 2 — Installing DROP Rule: {src_ip} ↔ {dst_ip}  (proto={protocol or 'all-IP'})")

    # Ensure default forwarding exists (so non-blocked traffic still flows)
    install_default_forwarding(switch_name)

    # Install bidirectional drop between the chosen pair
    block_hosts(switch_name, src_ip, dst_ip, protocol=protocol, bidirectional=True)

    info("Flow table after DROP rule installation:")
    show_flows(switch_name)


def phase_verify_drop(net, hosts, switch_name, src_ip, dst_ip, count):
    """Phase 3: Verify DROP is enforced; other traffic unaffected."""
    header("PHASE 3 — Verification: Drop Enforced + Others Unaffected")

    # Build (name→host) lookup
    by_ip = {h.IP(): h for h in hosts}
    h_src = by_ip.get(src_ip)
    h_dst = by_ip.get(dst_ip)

    if not h_src or not h_dst:
        fail(f"Cannot find hosts for {src_ip} / {dst_ip}")
        return False

    # Determine which pairs are blocked
    drop_pairs = {
        (h_src.name, h_dst.name),
        (h_dst.name, h_src.name),
    }

    info(f"Pairs {drop_pairs} → expect 100% loss")
    info(f"All other pairs → expect 0% loss")

    results = run_connectivity_matrix(hosts, count=count, expect_drop_pairs=drop_pairs)
    all_ok = all(results.values())

    # Show counter stats
    print_drop_stats(switch_name)

    if all_ok:
        ok("PHASE 3 PASSED — Drop rules working correctly")
    else:
        fail("PHASE 3 FAILED — Some expectations not met")
    return all_ok


def phase_regression(switch_name, src_ip, dst_ip):
    """Phase 4: Confirm DROP rules still present (regression test)."""
    header("PHASE 4 — Regression Test: Rules Persist")

    # Check src→dst direction
    exists_fwd = check_drop_rule_exists(switch_name, src_ip, dst_ip)
    exists_rev = check_drop_rule_exists(switch_name, dst_ip, src_ip)

    if exists_fwd:
        ok(f"DROP rule {src_ip} → {dst_ip} present in flow table ✓")
    else:
        fail(f"DROP rule {src_ip} → {dst_ip} MISSING from flow table!")

    if exists_rev:
        ok(f"DROP rule {dst_ip} → {src_ip} present in flow table ✓")
    else:
        fail(f"DROP rule {dst_ip} → {src_ip} MISSING from flow table!")

    passed = exists_fwd and exists_rev
    if passed:
        ok("Regression test PASSED — rules persist during runtime")
    else:
        fail("Regression test FAILED")
    return passed


def phase_counter_check(switch_name):
    """Phase 4b: Check that DROP rules actually matched packets."""
    header("PHASE 4b — Drop Rule Hit Counters")
    stats = get_drop_rule_stats(switch_name)
    if not stats:
        fail("No DROP rule stats found!")
        return False
    all_hit = True
    for s in stats:
        if s['packets'] > 0:
            ok(f"{s['src']:15s} → {s['dst']:15s}  matched {s['packets']} packet(s) ({s['bytes']} bytes)")
        else:
            fail(f"{s['src']:15s} → {s['dst']:15s}  counter = 0 — rule never matched!")
            all_hit = False
    return all_hit


def phase_unblock(switch_name, src_ip, dst_ip, hosts, count):
    """Phase 5: Remove DROP rules, verify restored connectivity."""
    header(f"PHASE 5 — Unblock: Remove DROP Rules for {src_ip} ↔ {dst_ip}")
    unblock_hosts(switch_name, src_ip, dst_ip)
    info("Flow table after unblock:")
    show_flows(switch_name)

    info("Re-running connectivity matrix (all pairs should pass)")
    results = run_connectivity_matrix(hosts, count=count)
    all_ok = all(results.values())
    if all_ok:
        ok("PHASE 5 PASSED — Connectivity fully restored")
    else:
        fail("PHASE 5 FAILED — Some pairs still unreachable after unblock")
    return all_ok


def phase_protocol_drop(switch_name, src_ip, dst_ip, hosts, count):
    """Bonus Phase: Protocol-specific drop (ICMP only)."""
    header("BONUS PHASE — Protocol-Specific Drop: ICMP only")
    info(f"Installing ICMP-only drop: {src_ip} → {dst_ip}")
    info("TCP traffic should still be allowed (ping=blocked, iperf=OK)")

    install_default_forwarding(switch_name)
    install_drop_rule(switch_name, src_ip, dst_ip, protocol='icmp', direction='both')
    show_flows(switch_name)

    by_ip = {h.IP(): h for h in hosts}
    h_src = by_ip[src_ip]
    h_dst = by_ip[dst_ip]

    # Ping should be blocked
    info("Testing ICMP (ping) — should be DROPPED:")
    r = ping_test(h_src, h_dst, count=count)
    print_ping_result(r, expect_drop=True)

    # TCP test via iperf (server on h_dst, client on h_src)
    info("Testing TCP (iperf3) — should be ALLOWED (if iperf3 installed):")
    try:
        h_dst.cmd('iperf3 -s -D -1')   # server, daemonize, exit after 1 client
        time.sleep(0.3)
        tcp_out = h_src.cmd(f'iperf3 -c {dst_ip} -t 2 2>&1')
        if 'connected' in tcp_out and 'receiver' in tcp_out:
            ok(f"TCP traffic still flows: {src_ip} → {dst_ip}")
        else:
            info(f"iperf3 output: {tcp_out[:200]}")
    except Exception as e:
        info(f"iperf3 test skipped: {e}")

    # Cleanup ICMP-specific rules
    delete_all_drop_rules(switch_name)
    info("ICMP drop rules removed")


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

def parse_args():
    p = argparse.ArgumentParser(
        description='Packet Drop Simulator — SDN with OVS (no external controller)',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__
    )
    p.add_argument('--src-ip',    default='10.0.0.1',
                   help='Source IP to block (default: 10.0.0.1 = h1)')
    p.add_argument('--dst-ip',    default='10.0.0.2',
                   help='Destination IP to block (default: 10.0.0.2 = h2)')
    p.add_argument('--protocol',  default=None,
                   choices=['icmp', 'tcp', 'udp', None, 'all'],
                   help='Protocol to drop (default: all IP traffic)')
    p.add_argument('--no-unblock', action='store_true',
                   help='Leave drop rules in place (do not run phase 5)')
    p.add_argument('--cli',       action='store_true',
                   help='Drop into Mininet CLI after tests')
    p.add_argument('--count',     type=int, default=5,
                   help='Ping count per test (default: 5)')
    p.add_argument('--bonus-protocol-test', action='store_true',
                   help='Run bonus ICMP-only drop test')
    return p.parse_args()


# ---------------------------------------------------------------------------
# Summary printer
# ---------------------------------------------------------------------------

def print_summary(phases: dict):
    header("FINAL SUMMARY")
    all_passed = True
    for name, passed in phases.items():
        if passed:
            ok(f"{name:40s} PASSED")
        else:
            fail(f"{name:40s} FAILED")
            all_passed = False
    print()
    if all_passed:
        print(f"  {BOLD}{GREEN}ALL PHASES PASSED ✓{RESET}")
    else:
        print(f"  {BOLD}{RED}SOME PHASES FAILED — review output above{RESET}")
    print()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    args = parse_args()
    protocol = None if args.protocol in (None, 'all') else args.protocol

    print(f"\n{BOLD}{'═'*60}")
    print("  Packet Drop Simulator — SDN with OVS (no external controller)")
    print(f"  Config: src={args.src_ip}  dst={args.dst_ip}  "
          f"proto={protocol or 'all-IP'}  count={args.count}")
    print(f"{'═'*60}{RESET}\n")

    # ── 1. Start Mininet ──────────────────────────────────────────────────
    info("Starting Mininet topology…")
    net, h1, h2, h3, s1 = create_topology()
    net.start()
    time.sleep(1.5)   # Let OVS initialise

    switch_name = s1.name   # 's1'
    hosts       = [h1, h2, h3]

    # Configure switch in standalone mode (no controller required)
    configure_switch_standalone(switch_name)

    # Install a base catch-all forwarding rule so traffic flows before
    # any specific rules are added.
    install_default_forwarding(switch_name)
    time.sleep(0.5)

    phases = {}

    try:
        # ── Phase 1: Baseline ─────────────────────────────────────────────
        phases['Phase 1: Baseline Connectivity'] = phase_baseline(
            net, hosts, count=args.count
        )

        # ── Phase 2: Install DROP ─────────────────────────────────────────
        phase_install_drop(switch_name, args.src_ip, args.dst_ip, protocol)

        # ── Phase 3: Verify DROP ──────────────────────────────────────────
        phases['Phase 3: Drop Enforced + Others OK'] = phase_verify_drop(
            net, hosts, switch_name, args.src_ip, args.dst_ip, count=args.count
        )

        # ── Phase 4: Regression ───────────────────────────────────────────
        phases['Phase 4: Regression (Rules Persist)'] = phase_regression(
            switch_name, args.src_ip, args.dst_ip
        )

        # ── Phase 4b: Counter check ───────────────────────────────────────
        phases['Phase 4b: Drop Counters > 0'] = phase_counter_check(switch_name)

        # ── Bonus: Protocol-specific test ─────────────────────────────────
        if args.bonus_protocol_test:
            # Clean up existing rules first, then run ICMP-specific test
            delete_all_drop_rules(switch_name)
            phase_protocol_drop(
                switch_name, args.src_ip, args.dst_ip, hosts, args.count
            )

        # ── Phase 5: Unblock ──────────────────────────────────────────────
        if not args.no_unblock:
            phases['Phase 5: Unblock + Restored Connectivity'] = phase_unblock(
                switch_name, args.src_ip, args.dst_ip, hosts, count=args.count
            )
        else:
            info("--no-unblock set — skipping phase 5, drop rules remain active")

        # ── Final summary ─────────────────────────────────────────────────
        print_summary(phases)

        # ── Optional CLI ──────────────────────────────────────────────────
        if args.cli:
            info("Dropping into Mininet CLI (type 'exit' to quit)…")
            CLI(net)

    finally:
        info("Stopping Mininet…")
        net.stop()
        info("Done.")


if __name__ == '__main__':
    main()
