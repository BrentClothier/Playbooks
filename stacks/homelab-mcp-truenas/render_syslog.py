"""Render the reviewed production definition with an owner-selected LAN IP."""
import ipaddress
import sys
from pathlib import Path

address = ipaddress.IPv4Address(sys.argv[1])
if not any(address in ipaddress.IPv4Network(net) for net in
           ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
    raise SystemExit("Require an explicit RFC1918 IPv4 address")
s = Path(__file__).with_name("compose.production.yml").read_text()
old = '      UNIFI_SYSLOG_ENABLED: "false"'
port = '      - "127.0.0.1:8765:8000"'
assert s.count(old) == s.count(port) == 1
s = s.replace(old, '      UNIFI_SYSLOG_ENABLED: "true"')
s = s.replace(port, port + f'\n      - "{address}:5514:5514/udp"')
sys.stdout.write(s)
