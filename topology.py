#!/usr/bin/env python3
"""
topology.py - Mininet Topology for Packet Drop Simulator
=========================================================
Creates a simple topology:
    h1 --- s1 --- h2
                |
               h3

No external SDN controller is used.
OVS is configured in standalone mode (acts as a learning switch by default).
Flow rules are injected manually via ovs-ofctl.

Usage:
    sudo python3 topology.py
"""

from mininet.net import Mininet
from mininet.node import OVSSwitch, Host
from mininet.link import TCLink
from mininet.log import setLogLevel, info
from mininet.cli import CLI
import subprocess
import time


def create_topology():
    """
    Build and return a Mininet network with:
      - 1 OVS switch (s1)
      - 3 hosts (h1, h2, h3)
    Returns the net object (not yet started).
    """
    # setLogLevel('info') can be called before this if desired
    net = Mininet(
        switch=OVSSwitch,
        host=Host,
        link=TCLink,
        controller=None,        # No external controller
        autoSetMacs=True,       # Assign MACs automatically
        autoStaticArp=True,     # Pre-populate ARP to avoid ARP drops before rules
        waitConnected=False
    )

    info("*** Adding hosts\n")
    h1 = net.addHost('h1', ip='10.0.0.1/24')
    h2 = net.addHost('h2', ip='10.0.0.2/24')
    h3 = net.addHost('h3', ip='10.0.0.3/24')

    info("*** Adding switch\n")
    s1 = net.addSwitch('s1', protocols='OpenFlow13', failMode='standalone')
    # failMode='standalone' → switch acts as a normal L2 learning switch
    # when no controller is present. We then layer our custom drop rules on top.

    info("*** Adding links\n")
    net.addLink(h1, s1)
    net.addLink(h2, s1)
    net.addLink(h3, s1)

    return net, h1, h2, h3, s1


def configure_switch_standalone(switch_name='s1'):
    """
    Ensure OVS switch runs in standalone (self-learning) mode so that
    traffic flows without a controller, then we add priority drop rules.
    """
    info(f"*** Configuring {switch_name} in standalone/secure mode\n")
    # Set OpenFlow 1.3 protocol
    subprocess.run(
        ['ovs-vsctl', 'set', 'bridge', switch_name, 'protocols=OpenFlow13'],
        check=True
    )
    # Remove any existing controller config
    subprocess.run(
        ['ovs-vsctl', 'del-controller', switch_name],
        check=False   # OK if none configured
    )
    info(f"    {switch_name} → standalone mode (no controller)\n")


def verify_connectivity(net, h1, h2, h3):
    """
    Quick 3-ping test between all host pairs.
    Returns a dict: {(src, dst): loss_pct}
    """
    pairs = [(h1, h2), (h1, h3), (h2, h3)]
    results = {}
    info("\n*** Verifying baseline connectivity (3 pings each)\n")
    for src, dst in pairs:
        loss = net.ping([src, dst], timeout=1)
        results[(src.name, dst.name)] = loss
        status = "OK" if loss == 0.0 else f"LOSS={loss}%"
        info(f"    {src.name} → {dst.name}: {status}\n")
    return results


if __name__ == '__main__':
    setLogLevel('info')
    net, h1, h2, h3, s1 = create_topology()
    net.start()

    # Brief pause to let OVS come up
    time.sleep(1)
    configure_switch_standalone('s1')

    info("\n*** Topology is UP. Type 'exit' to quit.\n")
    verify_connectivity(net, h1, h2, h3)

    CLI(net)
    net.stop()
