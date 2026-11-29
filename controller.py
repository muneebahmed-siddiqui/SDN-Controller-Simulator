import sys

from eventlet.green import select
from os_ken.base import app_manager
from os_ken.controller import event, ofp_event
from os_ken.controller.handler import CONFIG_DISPATCHER, DEAD_DISPATCHER, MAIN_DISPATCHER, set_ev_cls
from os_ken.lib import hub
from os_ken.lib.packet import ether_types, ipv4, packet
from os_ken.ofproto import ofproto_v1_3

from policy import HOSTS, POLICY, PROTOCOLS, forwarding_rules

FLOW_COOKIE = 0xCAFE
PROTOCOL_NUMBERS = {name.lower(): number for number, name in PROTOCOLS.items()}
COMMANDS = """help
show
allow <host1> <host2> <icmp|tcp|udp> <proactive|reactive>
block <host1> <host2> <icmp|tcp|udp>
Hosts: cs, admin, library, engineering
Changes apply in both directions. Press Ctrl+C to stop the controller."""


class ConsoleCommand(event.EventBase):
    def __init__(self, line):
        super().__init__()
        self.line = line


class CampusController(app_manager.OSKenApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.policy = {
            (min(left, right), max(left, right), protocol): mode
            for left, right, protocol, mode in POLICY
        }
        self.switches = {}
        self.console_thread = None
        self.rules = self.build_rules()
        self.logger.info("SDN Controller Started")

    def build_rules(self):
        entries = ((*pair, mode) for pair, mode in self.policy.items())
        return {
            (switch, ingress, src, dst, protocol): (output, mode)
            for switch, ingress, src, dst, protocol, output, mode in forwarding_rules(entries)
        }

    def start(self):
        super().start()
        if sys.stdin.isatty():
            self.console_thread = hub.spawn(self.read_console)
            self.threads.append(self.console_thread)

    def stop(self):
        if self.console_thread is not None:
            hub.kill(self.console_thread)
        super().stop()

    def read_console(self):
        print(COMMANDS, flush=True)
        print("sdn> ", end="", flush=True)
        while True:
            # Wait cooperatively so an idle prompt does not block OpenFlow I/O.
            select.select([sys.stdin], [], [])
            line = sys.stdin.readline()
            if not line:
                print(flush=True)
                return
            self.send_event(self.name, ConsoleCommand(line))

    @set_ev_cls(ConsoleCommand)
    def handle_console(self, command):
        self.run_command(command.line)
        print("sdn> ", end="", flush=True)

    def run_command(self, line):
        fields = line.lower().split()
        if not fields:
            return
        if fields == ["help"]:
            print(COMMANDS, flush=True)
            return
        if fields == ["show"]:
            connected = ", ".join(f"s{number}" for number in sorted(self.switches))
            print(f"Connected switches: {connected or 'none'}", flush=True)
            print("Allowed traffic (both directions):", flush=True)
            for (left, right, proto), mode in sorted(self.policy.items()):
                print(f"  {left} <-> {right} | {PROTOCOLS[proto]} | {mode}", flush=True)
            print("All other IPv4 traffic: Drop", flush=True)
            return

        action = fields[0]
        if (action == "allow" and len(fields) == 5
                or action == "block" and len(fields) == 4):
            _, left, right, name, *mode = fields
            protocol = PROTOCOL_NUMBERS.get(name)
            if (left in HOSTS and right in HOSTS and left != right and protocol is not None
                    and (not mode or mode[0] in ("proactive", "reactive"))):
                self.change_policy(action, left, right, protocol, mode[0] if mode else None)
                return
        print("Invalid command. Type help for syntax.", flush=True)

    def change_policy(self, action, left, right, protocol, mode):
        key = (*sorted((left, right)), protocol)
        old_mode = self.policy.get(key)
        if old_mode == mode:
            print(f"{left} <-> {right} {PROTOCOLS[protocol]} already "
                  f"{'allowed (' + mode + ')' if mode else 'blocked'}.", flush=True)
            return

        old_rules = self.rules
        if action == "allow":
            self.policy[key] = mode
        else:
            del self.policy[key]
        self.rules = self.build_rules()

        affected = set()
        for rule in sorted(old_rules.keys() | self.rules.keys()):
            previous, current = old_rules.get(rule), self.rules.get(rule)
            if previous == current:
                continue
            switch, ingress, src, dst, proto = rule
            datapath = self.switches.get(switch)
            if datapath is None:
                continue
            if previous is not None:
                self.delete_flows(datapath, self.flow_match(datapath, ingress, src, dst, proto))
            if current is not None and current[1] == "proactive":
                self.install_forwarding(datapath, ingress, src, dst, proto, *current)
            affected.add(switch)

        decision = f"Forward ({mode})" if mode else "Drop"
        updates = ", ".join(f"s{number}" for number in sorted(affected)) or "none"
        print(f"{left} <-> {right} | {PROTOCOLS[protocol]} | Action: {decision} | "
              f"Switch updates sent: {updates}", flush=True)

    def delete_flows(self, datapath, match=None):
        ofp = datapath.ofproto
        parser = datapath.ofproto_parser
        datapath.send_msg(parser.OFPFlowMod(
            datapath=datapath, table_id=0, cookie=FLOW_COOKIE, cookie_mask=0xffffffffffffffff,
            command=ofp.OFPFC_DELETE if match is None else ofp.OFPFC_DELETE_STRICT,
            priority=100, match=parser.OFPMatch() if match is None else match,
            out_port=ofp.OFPP_ANY, out_group=ofp.OFPG_ANY,
        ))

    def install_flow(self, datapath, priority, match, actions, idle_timeout=0):
        parser = datapath.ofproto_parser
        instructions = [
            parser.OFPInstructionActions(datapath.ofproto.OFPIT_APPLY_ACTIONS, actions)
        ]
        datapath.send_msg(parser.OFPFlowMod(
            datapath=datapath, cookie=FLOW_COOKIE, priority=priority, match=match,
            instructions=instructions, idle_timeout=idle_timeout,
        ))

    def flow_match(self, datapath, ingress, src, dst, protocol):
        return datapath.ofproto_parser.OFPMatch(
            in_port=ingress, eth_type=ether_types.ETH_TYPE_IP,
            ipv4_src=src, ipv4_dst=dst, ip_proto=protocol,
        )

    def install_forwarding(self, datapath, ingress, src, dst, protocol, output, mode):
        match = self.flow_match(datapath, ingress, src, dst, protocol)
        actions = [datapath.ofproto_parser.OFPActionOutput(output)]
        self.install_flow(datapath, 100, match, actions,
                          idle_timeout=30 if mode == "reactive" else 0)
        self.logger.info(
            "%s flow rule sent to s%d | %s -> %s | %s | Action: Forward | Output Port: %d",
            mode.capitalize(), datapath.id, src, dst, PROTOCOLS[protocol], output,
        )
        return actions

    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def configure_switch(self, event):
        datapath = event.msg.datapath
        parser = datapath.ofproto_parser
        ofp = datapath.ofproto
        self.switches[datapath.id] = datapath
        self.logger.info("Switch s%d connected", datapath.id)
        self.delete_flows(datapath)
        for (switch, ingress, src, dst, protocol), (output, mode) in self.rules.items():
            if switch == datapath.id and mode == "proactive":
                self.install_forwarding(datapath, ingress, src, dst, protocol, output, mode)
        # Request the whole frame so Packet-Out can carry the original bytes.
        controller_action = parser.OFPActionOutput(ofp.OFPP_CONTROLLER, ofp.OFPCML_NO_BUFFER)
        self.install_flow(datapath, 0, parser.OFPMatch(), [controller_action])

    @set_ev_cls(ofp_event.EventOFPStateChange, DEAD_DISPATCHER)
    def disconnect_switch(self, event):
        datapath = event.datapath
        if self.switches.get(datapath.id) is datapath:
            del self.switches[datapath.id]

    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def handle_packet(self, event):
        msg = event.msg
        datapath = msg.datapath
        ofp = datapath.ofproto
        parser = datapath.ofproto_parser
        ip = packet.Packet(msg.data).get_protocol(ipv4.ipv4)
        if ip is None:
            return

        ingress = msg.match["in_port"]
        self.logger.info(
            "Packet Received on s%d port %d\nSource: %s\nDestination: %s\nProtocol: %s",
            datapath.id, ingress, ip.src, ip.dst, PROTOCOLS.get(ip.proto, ip.proto),
        )
        self.logger.info("No matching flow rule found.")
        rule = self.rules.get((datapath.id, ingress, ip.src, ip.dst, ip.proto))
        if rule is None:
            self.logger.info("Action: Drop | No output port | Traffic is outside the policy.")
            return

        output, mode = rule
        self.logger.info("Controller installing a new flow rule...")
        actions = self.install_forwarding(datapath, ingress, ip.src, ip.dst, ip.proto, output, mode)
        datapath.send_msg(parser.OFPPacketOut(
            datapath=datapath, buffer_id=msg.buffer_id, in_port=ingress,
            actions=actions, data=msg.data if msg.buffer_id == ofp.OFP_NO_BUFFER else None,
        ))
        self.logger.info("Packet-Out sent to s%d on output port %d", datapath.id, output)

    @set_ev_cls(ofp_event.EventOFPErrorMsg, [CONFIG_DISPATCHER, MAIN_DISPATCHER])
    def report_switch_error(self, event):
        msg = event.msg
        self.logger.error("s%d rejected an OpenFlow message: type=%d code=%d",
                          msg.datapath.id, msg.type, msg.code)
