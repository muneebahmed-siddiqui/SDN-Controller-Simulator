# Each entry gives a host's IP, MAC address, and access switch.
HOSTS = {
    "cs": ("192.168.1.10", "02:00:00:00:00:01", 1),
    "admin": ("192.168.2.20", "02:00:00:00:00:02", 2),
    "library": ("192.168.3.30", "02:00:00:00:00:03", 3),
    "engineering": ("192.168.4.40", "02:00:00:00:00:04", 4),
}

# (left switch, left port, right switch, right port)
LINKS = ((1, 2, 2, 2), (2, 3, 3, 2), (3, 3, 4, 2))
HOST_PORT = 1
CONTROLLER_PORT = 6653
PROTOCOLS = {1: "ICMP", 6: "TCP", 17: "UDP"}

# Each policy entry permits both directions of communication.
POLICY = (
    ("cs", "admin", 1, "proactive"),
    ("cs", "admin", 6, "reactive"),
    ("library", "engineering", 17, "reactive"),
)


def forwarding_rules(policy=POLICY):
    """Yield (switch, ingress port, source IP, destination IP, protocol, egress port, mode)."""
    for left, right, protocol, mode in policy:
        for source, destination in ((left, right), (right, left)):
            src_ip, _, current = HOSTS[source]
            dst_ip, _, target = HOSTS[destination]
            ingress = HOST_PORT
            # The switches form a line, so each hop moves one step toward the target.
            while current != target:
                if current < target:
                    _, output, next_switch, next_ingress = LINKS[current - 1]
                else:
                    next_switch, next_ingress, _, output = LINKS[current - 2]
                yield current, ingress, src_ip, dst_ip, protocol, output, mode
                current, ingress = next_switch, next_ingress
            yield current, ingress, src_ip, dst_ip, protocol, HOST_PORT, mode
