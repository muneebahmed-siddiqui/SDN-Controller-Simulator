# SDN Controller Simulator

A Python-based Software-Defined Networking project that centrally controls communication between university departments using **Mininet, Open vSwitch, OS-Ken, and OpenFlow 1.3**.

The controller supports proactive and reactive forwarding rules based on source IP, destination IP, and IP protocol. Users generate traffic from the Mininet CLI and observe forwarding decisions in the controller terminal.

## Features

- Four-switch Mininet topology with four department hosts.
- Centralized Python SDN controller.
- Forwarding rules matching source IP, destination IP, protocol, and ingress port.
- Proactive rule installation when switches connect.
- Reactive rule installation when allowed traffic triggers a flow miss.
- Default-deny handling for IPv4 traffic outside the active policy.
- Live commands to allow or block communication.
- Logs showing packet details, forwarding decisions, and selected output ports.
- Flow-table inspection and packet counters through Open vSwitch.

## Network Topology

```mermaid
flowchart TB
    C["Python SDN Controller<br/>OS-Ken · OpenFlow 1.3"]
    C -.-> S1["s1"]
    C -.-> S2["s2"]
    C -.-> S3["s3"]
    C -.-> S4["s4"]

    S1 --- S2
    S2 --- S3
    S3 --- S4

    S1 --- H1["Computer Science<br/>192.168.1.10"]
    S2 --- H2["Administration<br/>192.168.2.20"]
    S3 --- H3["Library<br/>192.168.3.30"]
    S4 --- H4["Engineering<br/>192.168.4.40"]
```

Solid links carry department traffic. Dashed links represent OpenFlow control connections.

| Department | Mininet host | IP address | Switch | Switch access port |
|---|---|---|---|---|
| Computer Science | `cs` | `192.168.1.10/16` | `s1` | 1 |
| Administration | `admin` | `192.168.2.20/16` | `s2` | 1 |
| Library | `library` | `192.168.3.30/16` | `s3` | 1 |
| Engineering | `engineering` | `192.168.4.40/16` | `s4` | 1 |

### Inter-switch connections

| Connection | First switch port | Second switch port |
|---|---|---|
| s1 ↔ s2 | s1 port 2 | s2 port 2 |
| s2 ↔ s3 | s2 port 3 | s3 port 2 |
| s3 ↔ s4 | s3 port 3 | s4 port 2 |

All hosts use the `192.168.0.0/16` subnet. Static ARP entries provide the destination MAC addresses.

## Project Files

| File | Purpose |
|---|---|
| `topology.py` | Creates the Mininet hosts, switches, and links. Starts the interactive CLI or automated demo. |
| `controller.py` | Handles switch connections, packet events, forwarding-rule installation, and live policy commands. |
| `policy.py` | Defines host information, topology links, and default traffic permissions. Calculates forwarding instructions for each path. |
| `requirements.txt` | Specifies the Python controller dependency. |
| `README.md` | Provides setup instructions and usage examples. |

## Requirements

Run the network on Kali Linux or another compatible Debian-based Linux system with administrator privileges.

- Python 3
- Mininet
- Open vSwitch
- OS-Ken 3.1.1
- `ping` and `curl` for testing

The project pins OS-Ken to `3.1.1` because it uses the `osken-manager` launcher.

## Installation

Run the following commands inside the project directory.

### Install the network tools

```bash
sudo apt update
sudo apt install mininet openvswitch-switch python3-venv pipx iputils-ping curl
sudo service openvswitch-switch start
```

### Install the controller

```bash
pipx install 'os-ken==3.1.1'
```

Alternatively, install the controller dependencies in a project virtual environment.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

## Run the Project

Open two terminals in the project directory.

### Terminal 1 — Start the controller

For the pipx installation, run:

```bash
~/.local/bin/osken-manager --ofp-listen-host 127.0.0.1 --ofp-tcp-listen-port 6653 controller.py
```

For the virtual environment installation, run:

```bash
.venv/bin/osken-manager --ofp-listen-host 127.0.0.1 --ofp-tcp-listen-port 6653 controller.py
```

The controller listens for OpenFlow connections on `127.0.0.1:6653`.

### Terminal 2 — Start Mininet

```bash
sudo python3 topology.py
```

When the switches connect, the controller installs the proactive rules. The `mininet>` prompt lets you generate traffic manually.

## Default Traffic Policy

Each permission applies in both directions.

| Department pair | Protocol | Installation mode |
|---|---|---|
| CS ↔ Administration | ICMP | Proactive |
| CS ↔ Administration | TCP | Reactive |
| Library ↔ Engineering | UDP | Reactive |

Other IPv4 traffic is denied unless an additional permission is added.

## Manual Testing

Enter the following network commands at the `mininet>` prompt.

### Inspect the topology

```text
nodes
net
```

### Test proactive ICMP forwarding

Inspect the flow table before sending traffic.

```text
sh ovs-ofctl -O OpenFlow13 dump-flows s1
cs ping -c 3 192.168.2.20
```

The CS → Administration ICMP rule should already exist. Its action on `s1` is `output:2`.

### Test denied traffic

With the default policy, run:

```text
cs ping -c 2 -W 1 192.168.4.40
```

The ping should time out. The controller logs the unmatched packet and `Action: Drop`.

### Allow ICMP reactively

Enter this command at the controller’s `sdn>` prompt:

```text
allow cs engineering icmp reactive
```

Then run this command in Mininet:

```text
cs ping -c 3 192.168.4.40
```

The first matching packet triggers reactive rule installation. For traffic toward Engineering, the output ports are:

| Switch | Output port |
|---|---|
| s1 | 2 |
| s2 | 3 |
| s3 | 3 |
| s4 | 1 |

Repeat the ping within 30 seconds to exercise the installed rules.

### Test TCP forwarding

The default policy permits TCP between CS and Administration.

Start an HTTP server on Administration:

```text
admin python3 -m http.server 8080 --bind 192.168.2.20 >/tmp/sdn-http.log 2>&1 &
```

Send a request from CS:

```text
cs curl --max-time 5 -o /dev/null -w 'HTTP %{http_code}\n' http://192.168.2.20:8080/
```

A successful request prints `HTTP 200`. The first connection triggers TCP rule installation.

### Test UDP forwarding

The default policy permits UDP between Library and Engineering.

Start a receiver on Engineering:

```text
engineering python3 -u -c 'import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.bind(("192.168.4.40",9090)); print(s.recvfrom(1024))' >/tmp/sdn-udp.log 2>&1 &
```

Send a message from Library:

```text
library python3 -c 'import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.sendto(b"Hello from Library",("192.168.4.40",9090))'
```

Read the receiver output:

```text
engineering cat /tmp/sdn-udp.log
```

The output should contain `Hello from Library`. The receiver exits after receiving one message, so start it again before repeating the test.

## Controller Commands

Enter these commands at the `sdn>` prompt.

| Command | Effect |
|---|---|
| `help` | Displays supported commands. |
| `show` | Displays connected switches and active permissions. |
| `allow cs engineering icmp reactive` | Authorizes ICMP and installs forwarding rules when matching traffic arrives. |
| `allow cs engineering icmp proactive` | Authorizes ICMP and immediately sends rules to connected switches. |
| `block cs engineering icmp` | Removes the permission and matching forwarding rules. |

Supported protocol names are `icmp`, `tcp`, and `udp`.

Changes made through these commands last for the controller session.

## Add a Permanent Permission

Edit the `POLICY` tuple in `policy.py`.

For example, add this entry to permit reactive ICMP communication between CS and Engineering:

```python
("cs", "engineering", 1, "reactive"),
```

Protocol numbers are:

| Protocol | Number |
|---|---|
| ICMP | 1 |
| TCP | 6 |
| UDP | 17 |

Restart the controller after editing the file.

## How Forwarding Works

### Proactive installation

When a switch connects, the controller sends its proactive forwarding rules before matching traffic arrives.

### Reactive installation

1. A packet reaches a switch without a specific matching forwarding rule.
2. The table-miss rule sends a `Packet-In` to the controller.
3. The controller checks the packet against its active permissions.
4. For allowed traffic, the controller sends a `Flow-Mod` to install a forwarding rule.
5. It sends a `Packet-Out` to forward the original packet.
6. Subsequent matching packets use the installed rule.

Reactive rules expire after **30 seconds of inactivity**. The next allowed packet can trigger installation again.

### Denied traffic

When no permission matches, the controller logs `Action: Drop` and exits the packet handler without sending a `Packet-Out`.

This implementation installs no explicit drop entry for that packet, so subsequent unmatched packets also reach the controller.

## Inspect Installed Rules

Run these commands in Mininet:

```text
sh ovs-ofctl -O OpenFlow13 dump-flows s1
sh ovs-ofctl -O OpenFlow13 dump-flows s2
sh ovs-ofctl -O OpenFlow13 dump-flows s3
sh ovs-ofctl -O OpenFlow13 dump-flows s4
```

Useful fields include:

| Field | Meaning |
|---|---|
| `in_port` | Incoming switch port. |
| `nw_src` | Source IP address. |
| `nw_dst` | Destination IP address. |
| `icmp`, `tcp`, or `udp` | Matched IP protocol. |
| `actions=output:2` | Forward through switch port 2. |
| `n_packets` | Number of packets matched by the rule. |
| `idle_timeout=30` | Remove the rule after 30 seconds without matching traffic. |

## Example Controller Output

```text
SDN Controller Started
...
Packet Received on s1 port 1
Source: 192.168.1.10
Destination: 192.168.2.20
Protocol: TCP
No matching flow rule found.
Controller installing a new flow rule...
Reactive flow rule sent to s1 | 192.168.1.10 -> 192.168.2.20 | TCP | Action: Forward | Output Port: 2
Packet-Out sent to s1 on output port 2
```

The controller logs its forwarding instructions. Ping replies, HTTP responses, or received UDP messages provide evidence of end-to-end delivery.

## Automated Demo

With the controller running its default policy, start:

```bash
sudo python3 topology.py --demo
```

The demo checks proactive ICMP forwarding, reactive TCP installation and reuse, reactive UDP forwarding, and denied ICMP traffic. It stops Mininet after completing the checks.

## Troubleshooting

### Invalid interface name

Linux interface names support up to 15 characters. The generated name `engineering-eth0` exceeds that limit.

In `topology.py`, ensure the host link uses a short interface name:

```python
net.addLink(
    host,
    switches[number],
    port2=HOST_PORT,
    intfName1=f"h{number}-eth0",
)
```

### No controller connection

Start the controller before Mininet. Both must use the same controller address and port.

Check that Open vSwitch is running:

```bash
sudo service openvswitch-switch start
```

### Leftover interfaces from a failed run

After stopping the lab, clean up Mininet:

```bash
sudo mn -c
```

Then start the topology again.

## Stop the Project

Enter `exit` at the Mininet prompt. Press `Ctrl+C` in the controller terminal.

## Scope

This educational project uses a fixed four-switch chain, explicit port mappings, and static ARP entries. Forwarding rules match IPv4 source, destination, protocol, and ingress port. Live policy changes remain active for the current controller session.
