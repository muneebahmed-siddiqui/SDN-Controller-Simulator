import argparse
import re
import subprocess
import sys
import time

from mininet.cli import CLI
from mininet.log import setLogLevel
from mininet.net import Mininet
from mininet.node import OVSSwitch, RemoteController

from policy import CONTROLLER_PORT, HOST_PORT, HOSTS, LINKS, forwarding_rules


def start_network():
    net = Mininet(controller=None, switch=OVSSwitch, build=False, autoSetMacs=False)
    net.addController("c0", controller=RemoteController, ip="127.0.0.1", port=CONTROLLER_PORT)
    switches = {
        number: net.addSwitch(f"s{number}", dpid=f"{number:016x}",
                              protocols="OpenFlow13", failMode="secure")
        for number in range(1, 5)
    }
    for name, (ip, mac, number) in HOSTS.items():
        host = net.addHost(name, ip=f"{ip}/16", mac=mac)
        net.addLink(host, switches[number], port2=HOST_PORT, intfName1=f"h{number}-eth0")
    for left, left_port, right, right_port in LINKS:
        net.addLink(switches[left], switches[right], port1=left_port, port2=right_port)
    return net


def wait_for_rules(net):
    deadline = time.monotonic() + 10
    for switch in net.switches:
        while time.monotonic() < deadline:
            flows = dump_flows(switch)
            if "priority=0 actions=CONTROLLER" in flows:
                break
            time.sleep(0.1)
        else:
            raise RuntimeError(f"No table-miss rule on {switch.name}. Start the controller first.")


def dump_flows(switch):
    return subprocess.check_output(
        ["ovs-ofctl", "-O", "OpenFlow13", "dump-flows", switch.name], text=True
    )


def flow_packets(net, rule):
    switch, ingress, source, destination, protocol, output, _ = rule
    protocol_name = {1: "icmp", 6: "tcp", 17: "udp"}[protocol]
    for line in dump_flows(net[f"s{switch}"]).splitlines():
        match, separator, action = line.partition(" actions=")
        if not separator or action.strip() != f"output:{output}":
            continue
        fields = set(re.split(r"[,\s]+", match))
        expected = {
            protocol_name, "priority=100", f"in_port={ingress}",
            f"nw_src={source}", f"nw_dst={destination}",
        }
        if expected <= fields:
            return int(re.search(r"\bn_packets=(\d+)", match).group(1))
    return None


def verify_forwarding(net, rules, before):
    for rule, previous in zip(rules, before, strict=True):
        packets = flow_packets(net, rule)
        switch, _, source, destination, _, output, _ = rule
        if packets is None or packets <= (previous if previous is not None else 0):
            raise RuntimeError(f"Expected forwarded packets on s{switch}, port {output}")
        print(f"s{switch} | {source} -> {destination} | Action: Forward | "
              f"Output Port: {output} | Packets: {previous or 0} -> {packets}", flush=True)


SERVER = r"""
import socket, sys
kind = socket.SOCK_STREAM if sys.argv[2] == "TCP" else socket.SOCK_DGRAM
with socket.socket(type=kind) as server:
    server.bind((sys.argv[1], 8080))
    server.settimeout(10)
    if kind == socket.SOCK_STREAM:
        server.listen(1)
        print("ready", flush=True)
        for _ in range(2):
            conn, _ = server.accept()
            with conn:
                conn.settimeout(4)
                with conn.makefile("rb") as stream:
                    conn.sendall(stream.readline(1024))
    else:
        print("ready", flush=True)
        payload, peer = server.recvfrom(1024)
        server.sendto(payload, peer)
"""

CLIENT = r"""
import socket, sys
kind = socket.SOCK_STREAM if sys.argv[2] == "TCP" else socket.SOCK_DGRAM
with socket.socket(type=kind) as client:
    client.settimeout(4)
    client.connect((sys.argv[1], 8080))
    payload = b"campus SDN\n"
    client.sendall(payload)
    if kind == socket.SOCK_STREAM:
        with client.makefile("rb") as stream:
            reply = stream.readline(1024)
    else:
        reply = client.recv(1024)
    if reply != payload:
        raise SystemExit(f"Unexpected reply: {reply!r}")
"""


def run_echo(net, source, destination, protocol, count):
    host = net[destination]
    server = host.popen([sys.executable, "-u", "-c", SERVER, host.IP(), protocol],
                        stdout=subprocess.PIPE, text=True)
    try:
        if server.stdout.readline().strip() != "ready":
            raise RuntimeError(f"{protocol} server on {destination} failed to start")
        for attempt in range(1, count + 1):
            client = net[source].popen([sys.executable, "-c", CLIENT, host.IP(), protocol])
            if client.wait(timeout=6) != 0:
                raise RuntimeError(f"{protocol} exchange failed on attempt {attempt}")
            print(f"{protocol} attempt {attempt}: Packet Successfully Forwarded "
                  f"({source} received the echo from {destination}).", flush=True)
            yield attempt
    finally:
        if server.poll() is None:
            server.terminate()
        server.wait()
        server.stdout.close()


def ping(net, source, destination):
    host = net[source]
    with host.popen(["ping", "-n", "-c", "1", "-W", "1", net[destination].IP()]) as process:
        return process.wait()


def run_demo(net):
    icmp = [rule for rule in forwarding_rules() if rule[4] == 1]
    tcp = [rule for rule in forwarding_rules() if rule[4] == 6]
    udp = [rule for rule in forwarding_rules() if rule[4] == 17]

    print("\n1. Proactive ICMP: cs -> admin", flush=True)
    before = [flow_packets(net, rule) for rule in icmp]
    if any(count is None for count in before):
        raise RuntimeError("Expected proactive ICMP rules on both switches before sending traffic")
    print("Verified proactive ICMP rules before sending traffic.", flush=True)
    if ping(net, "cs", "admin") != 0:
        raise RuntimeError("Proactive ICMP ping failed")
    verify_forwarding(net, icmp, before)

    print("\n2. Reactive TCP: cs -> admin", flush=True)
    before = [flow_packets(net, rule) for rule in tcp]
    if any(count is not None for count in before):
        raise RuntimeError("TCP flows already exist. Restart the lab for a clean demo.")
    for attempt in run_echo(net, "cs", "admin", "TCP", count=2):
        verify_forwarding(net, tcp, before)
        before = [flow_packets(net, rule) for rule in tcp]
        if attempt == 2:
            print("Verified the second TCP connection reused the installed flows.")

    print("\n3. Reactive UDP: library -> engineering", flush=True)
    before = [flow_packets(net, rule) for rule in udp]
    if any(count is not None for count in before):
        raise RuntimeError("UDP flows already exist. Restart the lab for a clean demo.")
    for _ in run_echo(net, "library", "engineering", "UDP", count=1):
        pass
    # The first datagram in each direction may be forwarded via Packet-Out,
    # which does not increment the newly installed flow's packet counter.
    for _ in run_echo(net, "library", "engineering", "UDP", count=1):
        verify_forwarding(net, udp, [0] * len(udp))

    print("\n4. Denied ICMP: cs -> engineering", flush=True)
    if ping(net, "cs", "engineering") != 1:
        raise RuntimeError("Expected the denied ping to time out")
    print("PASS: proactive forwarding, reactive installation and reuse, and policy drop.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="run the checks and exit")
    args = parser.parse_args()
    setLogLevel("info")
    net = start_network()
    try:
        net.start()
        net.staticArp()
        wait_for_rules(net)
        if args.demo:
            run_demo(net)
        else:
            CLI(net)
    finally:
        net.stop()


if __name__ == "__main__":
    main()
