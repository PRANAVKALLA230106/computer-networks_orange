# Packet Drop Simulator using SDN (OVS + Mininet, no external controller)

A complete, self-contained Python project that demonstrates **programmatic
OpenFlow packet dropping** using Open vSwitch (`ovs-ofctl`) and Mininet,
**without Ryu, POX, or any external SDN controller**.

---

## Project Structure

```
packet_drop_simulator/
├── topology.py          ← Mininet topology (3 hosts + 1 OVS switch)
├── controller_logic.py  ← OpenFlow rule manager (install/delete/query via ovs-ofctl)
├── test_script.py       ← Full test suite with before/after comparison
└── README.md            ← This file
```

---

## Architecture

```
         h1 (10.0.0.1)
          |
          |  eth0
         s1  (OVS switch — OpenFlow 1.3, standalone mode)
          |  eth1          eth2
          |                |
    h2 (10.0.0.2)    h3 (10.0.0.3)
```

**Key design choices:**

| Aspect | Choice | Why |
|---|---|---|
| Switch mode | `failMode=standalone` | Acts as L2 learning switch without a controller |
| OpenFlow version | 1.3 | Widely supported, supports match+action model |
| Drop mechanism | `ovs-ofctl add-flow … actions=drop` | Native OVS CLI, no controller needed |
| Priority | DROP=1000, NORMAL=100, miss=0 | Higher priority rules are matched first |
| Cookie tagging | `0xdead` (drop), `0xbeef` (allow) | Makes selective deletion easy |

---

## Prerequisites

```bash
# Install Mininet (Ubuntu/Debian)
sudo apt-get update
sudo apt-get install -y mininet openvswitch-switch python3

# Verify OVS is running
sudo systemctl start openvswitch-switch
sudo ovs-vsctl show

# Optional: iperf3 for TCP tests
sudo apt-get install -y iperf3
```

---

## Quick Start

```bash
# Clone / copy the project, then:
cd packet_drop_simulator

# Run the full test suite (default: block h1 ↔ h2)
sudo python3 test_script.py

# Custom hosts
sudo python3 test_script.py --src-ip 10.0.0.1 --dst-ip 10.0.0.3

# ICMP-only block (TCP still allowed)
sudo python3 test_script.py --protocol icmp

# Keep drop rules active + open CLI
sudo python3 test_script.py --no-unblock --cli

# Run bonus protocol-specific test
sudo python3 test_script.py --bonus-protocol-test

# Run topology alone (interactive CLI)
sudo python3 topology.py
```

---

## CLI Options

```
--src-ip    <IP>     Source IP to block        (default: 10.0.0.1)
--dst-ip    <IP>     Destination IP to block   (default: 10.0.0.2)
--protocol  <proto>  icmp|tcp|udp|all          (default: all IP)
--no-unblock         Leave drop rules in place
--cli                Open Mininet CLI after tests
--count     <N>      Ping count per test       (default: 5)
--bonus-protocol-test  Run ICMP-specific drop demo
```

---

## How OpenFlow Drop Rules Work

OVS maintains a **flow table** ordered by priority.  For each packet, OVS
walks the table from highest to lowest priority and applies the first match.

```
Priority 1000  ip,nw_src=10.0.0.1,nw_dst=10.0.0.2  → actions=drop
Priority 1000  ip,nw_src=10.0.0.2,nw_dst=10.0.0.1  → actions=drop
Priority  100  ip                                    → actions=NORMAL
Priority    0  (table-miss)                          → actions=NORMAL
```

A packet from h1 (10.0.0.1) to h2 (10.0.0.2) hits priority 1000 → **dropped**.
A packet from h1 to h3 (10.0.0.3) hits priority 100 → **forwarded normally**.

---

## Expected Sample Output

```
════════════════════════════════════════════════════════════
  Packet Drop Simulator — SDN with OVS (no external controller)
  Config: src=10.0.0.1  dst=10.0.0.2  proto=all-IP  count=5
════════════════════════════════════════════════════════════

════════════════════════════════════════════════════════════
  PHASE 1 — Baseline Connectivity (no drop rules)
════════════════════════════════════════════════════════════
  »  All hosts should be able to ping each other.
  ✓  h1   → h2   (10.0.0.2)  PASS  loss=0.0%  rtt=0.50 ms
  ✓  h1   → h3   (10.0.0.3)  PASS  loss=0.0%  rtt=0.48 ms
  ✓  h2   → h1   (10.0.0.1)  PASS  loss=0.0%  rtt=0.47 ms
  ✓  h2   → h3   (10.0.0.3)  PASS  loss=0.0%  rtt=0.51 ms
  ✓  h3   → h1   (10.0.0.1)  PASS  loss=0.0%  rtt=0.49 ms
  ✓  h3   → h2   (10.0.0.2)  PASS  loss=0.0%  rtt=0.46 ms
  ✓  Baseline PASSED — all host pairs communicating normally

════════════════════════════════════════════════════════════
  PHASE 2 — Installing DROP Rule: 10.0.0.1 ↔ 10.0.0.2
════════════════════════════════════════════════════════════
  [Flow table shows 2 new drop entries at priority 1000]

════════════════════════════════════════════════════════════
  PHASE 3 — Verification: Drop Enforced + Others Unaffected
════════════════════════════════════════════════════════════
  »  Pairs {('h1','h2'),('h2','h1')} → expect 100% loss
  ✓  h1   → h2   (10.0.0.2)  DROP confirmed  loss=100.0%  rtt=N/A
  ✓  h1   → h3   (10.0.0.3)  PASS  loss=0.0%  rtt=0.48 ms
  ✓  h2   → h1   (10.0.0.1)  DROP confirmed  loss=100.0%  rtt=N/A
  ✓  h2   → h3   (10.0.0.3)  PASS  loss=0.0%  rtt=0.50 ms
  ✓  h3   → h1   (10.0.0.1)  PASS  loss=0.0%  rtt=0.47 ms
  ✓  h3   → h2   (10.0.0.2)  PASS  loss=0.0%  rtt=0.49 ms
  ✓  PHASE 3 PASSED — Drop rules working correctly

════════════════════════════════════════════════════════════
  PHASE 4 — Regression Test: Rules Persist
════════════════════════════════════════════════════════════
  ✓  DROP rule 10.0.0.1 → 10.0.0.2 present in flow table ✓
  ✓  DROP rule 10.0.0.2 → 10.0.0.1 present in flow table ✓
  ✓  Regression test PASSED — rules persist during runtime

════════════════════════════════════════════════════════════
  PHASE 4b — Drop Rule Hit Counters
════════════════════════════════════════════════════════════
  ✓  10.0.0.1        → 10.0.0.2         matched 5 packet(s) (490 bytes)
  ✓  10.0.0.2        → 10.0.0.1         matched 5 packet(s) (490 bytes)

════════════════════════════════════════════════════════════
  PHASE 5 — Unblock: Remove DROP Rules for 10.0.0.1 ↔ 10.0.0.2
════════════════════════════════════════════════════════════
  ✓  h1   → h2   (10.0.0.2)  PASS  loss=0.0%  rtt=0.51 ms
  ✓  h1   → h3   (10.0.0.3)  PASS  loss=0.0%  rtt=0.47 ms
  ...
  ✓  PHASE 5 PASSED — Connectivity fully restored

════════════════════════════════════════════════════════════
  FINAL SUMMARY
════════════════════════════════════════════════════════════
  ✓  Phase 1: Baseline Connectivity             PASSED
  ✓  Phase 3: Drop Enforced + Others OK         PASSED
  ✓  Phase 4: Regression (Rules Persist)        PASSED
  ✓  Phase 4b: Drop Counters > 0               PASSED
  ✓  Phase 5: Unblock + Restored Connectivity   PASSED

  ALL PHASES PASSED ✓
```

---

## Manual OVS Commands Reference

```bash
# List all flows on s1
sudo ovs-ofctl -O OpenFlow13 dump-flows s1

# Add drop rule: h1 → h2 (ICMP only)
sudo ovs-ofctl -O OpenFlow13 add-flow s1 \
  "priority=1000,icmp,nw_src=10.0.0.1,nw_dst=10.0.0.2,actions=drop"

# Delete all flows with our cookie (drop rules)
sudo ovs-ofctl -O OpenFlow13 del-flows s1 "cookie=0xdead/-1"

# Flush all flows
sudo ovs-ofctl -O OpenFlow13 del-flows s1

# Show OVS bridge info
sudo ovs-vsctl show
```

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `ovs-vsctl: command not found` | `sudo apt install openvswitch-switch` |
| OVS not running | `sudo systemctl start openvswitch-switch` |
| Ping works even after drop rule | Check priority (must be > 100); run `dump-flows` |
| `RTNETLINK answers: File exists` | Previous Mininet session not cleaned: `sudo mn -c` |
| h1 can't ping h3 either | Default forwarding rule missing; check `install_default_forwarding` |

Clean up stale Mininet state:
```bash
sudo mn -c
```
