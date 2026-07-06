# Open5GS 5G Core with Docker Compose

This repository builds Open5GS 2.8.0 from `third_party/open5gs` into one
Alpine-based image. Docker Compose runs each 5G network function in its own
container and uses MongoDB 8.2.11 for subscriber and policy data.

## Requirements

- Docker Engine with Docker Compose v2
- Linux kernel SCTP support
- `/dev/net/tun`
- At least 3 CPU cores and 4 GiB available to Docker is recommended

Podman Compose can render and build this deployment. macOS VM port forwarders
do not support publishing SCTP, so use the macOS override:

```sh
podman compose -f docker-compose.yaml -f docker-compose.macos.yaml up -d
```

This starts the core without publishing AMF port `38412/SCTP` to macOS. A gNB
must run in a container attached to the Compose `ran` network and connect to
`10.34.0.5:38412`. For a gNB running directly on the host or another machine,
run this deployment on a Linux host with SCTP-capable container networking.
The override also runs only the UPF as privileged because rootless Podman
machines otherwise deny the container access to `/dev/net/tun`.
It uses MongoDB `7.0.12-jammy` with a separate `mongodb-data-macos` volume because
MongoDB 8.2 can exit with signal 11 on the newer Linux kernel in the Podman VM.
The normal `mongodb-data` volume is preserved.
MongoDB is published only to macOS loopback at `127.0.0.1:27017`, allowing the
Open5GS WebUI to run directly on macOS:

```sh
cd third_party/open5gs/webui
HOSTNAME=127.0.0.1 PORT=19999 \
  DB_URI='mongodb://admin:admin@127.0.0.1:27017/open5gs?authSource=admin' \
  bun run dev
```

## Start the core

```sh
docker compose build nrf
docker compose up -d
docker compose ps
```

On macOS with Podman, include `-f docker-compose.macos.yaml` in the build,
startup, logs, and shutdown commands.

Only `nrf` contains the image build definition. Compose builds
`open5gs:2.8.0-alpine` once, then every other network function reuses that
local image with pulling disabled.

Follow logs:

```sh
docker compose logs -f nrf scp amf smf upf
```

Stop the deployment while preserving MongoDB:

```sh
docker compose down
```

Delete the MongoDB database as well:

```sh
docker compose down -v
```

For Podman, replace `docker compose` with `podman compose`.

## Lab network settings

| Setting | Value |
|---|---|
| MCC / MNC | `999 / 70` |
| TAC | `1` |
| Slice | `SST 1` |
| DNN | `internet` |
| AMF NGAP | Docker host port `38412/SCTP` |
| UPF GTP-U | Docker host port `2152/UDP` |
| UE IPv4 pool | `10.45.0.0/16` |
| UE IPv6 pool | `2001:db8:cafe::/48` |

Configure the gNB to use the Docker host's reachable IP address. Do not use
the container-only `10.34.0.5` address unless the gNB is attached directly to
the `ran` Docker network.

Edit files under `config/open5gs/` to change PLMN, slice, DNN, or addresses,
then recreate the affected containers:

```sh
docker compose up -d --force-recreate
```

## Add subscribers

No WebUI is included. Use `mongosh`, an Open5GS provisioning script, or another
MongoDB client to insert subscriber records into the `open5gs` database.
MongoDB is not published to the host by default on Linux. Run a temporary
shell inside the MongoDB container:

```sh
docker compose exec mongodb mongosh \
  --username admin \
  --password admin \
  --authenticationDatabase admin \
  open5gs
```

The checked-in `admin/admin` credentials are isolated lab defaults. Change both
the MongoDB environment values and the `db_uri` in `udr.yaml` and `pcf.yaml`
before using this deployment on a shared or untrusted network.

## UE internet forwarding

The UPF entrypoint creates `ogstun`, assigns `10.45.0.1/16` and
`2001:db8:cafe::1/48`, and enables container forwarding. The Docker host must
also forward and NAT UE traffic toward its external interface.

Example Linux host rules:

```sh
sudo sysctl -w net.ipv4.ip_forward=1
sudo iptables -t nat -A POSTROUTING -s 10.45.0.0/16 ! -o ogstun -j MASQUERADE
sudo iptables -A FORWARD -s 10.45.0.0/16 -j ACCEPT
sudo iptables -A FORWARD -d 10.45.0.0/16 -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
```

Host firewall and NAT details vary by Docker installation. IPv6 requires a
routed prefix or equivalent IPv6 forwarding/NAT policy.

## Verify

```sh
ruby test/compose_contract_test.rb
docker compose config
docker compose exec upf ip address show ogstun
docker compose exec upf sysctl net.ipv4.ip_forward net.ipv6.conf.all.forwarding
docker compose logs nrf | grep -i registered
```

For an end-to-end check on the running macOS/Podman deployment:

```sh
make verify
```

This waits for registration and PDU-session setup, verifies the UE and UPF
tunnel interfaces and NAT rule, then sends four ICMP packets through the 5G
user plane.

## Capture traffic with Wireshark

On macOS, the Compose networks exist inside the Podman Linux VM, so Wireshark
cannot attach directly to them. Capture inside the containers and write the
PCAP files into the host-visible `captures/` directory instead.

Rebuild once after enabling capture support:

```sh
podman compose -f docker-compose.yaml -f docker-compose.macos.yaml build nrf ueransim-gnb
podman compose -f docker-compose.yaml -f docker-compose.macos.yaml up -d --force-recreate
```

Start a 30-second capture:

```sh
./scripts/capture-5g.sh 30
```

In another terminal, generate traffic:

```sh
podman exec 5gcore-ueransim-ue-1 ping -I uesimtun0 8.8.8.8
```

The script creates three files:

- `*-ue.pcap`: packets before and after they enter the UE tunnel.
- `*-gnb-n2-n3.pcap`: N2 SCTP/NGAP and N3 GTP-U traffic.
- `*-upf.pcap`: GTP-U and decapsulated data-network traffic.

Open them with:

```sh
open -a Wireshark captures/*.pcap
```

## pyvnet core and IMS bridge

The Baresip pyvnet demo creates synthetic SIP/RTP endpoints and writes virtual
packets to `pyvnet-live.pcap`. For Open5GS and IMS service traffic, use the
Docker namespace scanner:

```sh
make pyvnet-core-bridge
```

In another terminal:

```sh
make pyvnet-core-wireshark
```

This scanner enters each running Compose container network namespace with
`nsenter`, opens a pyvnet raw IPv4 socket on `eth0`, and writes packets to the
same PCAP file/live pipe style. It does not use tcpdump and does not change
routes, so it will not blackhole SIP REGISTER or other service traffic.

It writes:

- `captures/core-ims-pyvnet.log`
- `captures/core-ims-pyvnet.pcap`
- `pyvnet-core-live.pcap`

Run it where Podman containers exist. With Podman on macOS, that means inside
the Podman machine:

```sh
make pyvnet-core-bridge-vm
```

The scanned CIDR set covers the core, RAN, and UE/IMS pools:
`10.33.0.0/24`, `10.34.0.0/24`, `10.45.0.0/16`, and `10.46.0.0/16`.
Because this is raw IPv4 capture, the PCAP can contain TCP, UDP, SCTP, PFCP,
GTP-U, SIP, NGAP, ICMP, and other IPv4 protocols visible in the container
namespaces.

The old route-diverting TUN mode is available only for experiments and requires
explicit flags. Do not use it for normal Docker traffic scanning:

```sh
sudo python3 examples/core_ims_pyvnet_bridge.py --mode tun --forward --configure
```

Useful Wireshark display filters:

```text
ngap
sctp
gtp
gtp && icmp
icmp
ip.addr == 10.45.0.2
```

## Experimental Kamailio IMS

The Compose stack includes a lab IMS signaling chain built from the vendored
`third_party/kamailio` source:

```text
UE/SIP client -> P-CSCF :5060 -> I-CSCF :5060 -> S-CSCF :6060
```

Build and start it on macOS:

```sh
make ims
make ims-logs
```

The S-CSCF uses Kamailio's MongoDB connectors and stores its data in the
separate `kamailio` database on the existing MongoDB server. Containers connect
to `mongodb:27017`. From macOS, connect to the same server through the published
loopback port:

```sh
mongosh 'mongodb://admin:admin@127.0.0.1:27017/admin?authSource=admin' \
  --file config/kamailio/init.js
```

or:

```sh
./scripts/provision-ims-subscriber.sh
```

Delete the seeded IMS subscriber:

```sh
make ims-delete-subscriber
```

The seeded IMS identity is:

| Setting | Value |
|---|---|
| IMPI | `999700000000001` |
| IMPU | `sip:999700000000001@ims.test` |
| Realm | `ims.test` |
| K / OPc / AMF | Same values as the Open5GS and UERANSIM subscriber |
| P-CSCF | `10.33.0.120:5060` inside Compose; `127.0.0.1:5060` from macOS |

The private `ims.test` realm is served only by the authoritative DNS container
at `10.33.0.123`. It provides `pcscf.ims.test`, `icscf.ims.test`, and
`scscf.ims.test`, has recursion disabled, and never queries public or Internet
DNS. Open5GS advertises it to both the `internet` and `ims` PDU sessions. The
dedicated IPv4 `ims` DNN uses `10.46.0.0/16`.

Do not use `localhost` or `.local` as the IMS realm: `localhost` resolves to the
current UE/container, while `.local` is reserved for multicast DNS.

The S-CSCF retains the local AKA-vector path, but the Baresip lab accounts use
standard SIP Digest authentication. The 5G registration itself still uses 5G
AKA with the K, OPc, and AMF values stored in Open5GS.

UERANSIM establishes the 5G registration and PDU session but does not implement
an IMS/SIP or audio stack. Baresip supplies that layer for this lab.

## Two-subscriber voice call

The voice extension builds RTPengine and Baresip from the vendored
`third_party/rtpengine` and `third_party/baresip` trees. Baresip's required
`libre` dependency is pinned to v4.9.0 during the build.

Start the complete voice stack:

```sh
make voip
make verify-voip
```

It provisions:

| Endpoint | SIP identity | SIP password | Role |
|---|---|---|---|
| UE-A | `999700000000001@ims.test` | `voice-001` | Native macOS microphone and speaker |
| UE-B | `999700000000002@ims.test` | `voice-002` | Headless automatic echo endpoint |

Build and run native Baresip:

```sh
make voip-call
```

At the Baresip prompt, call UE-B:

```text
/dial sip:999700000000002@ims.test
```

Depending on the Baresip menu mode, entering the URI directly also starts the
call. Speak into the Mac microphone; UE-B returns the received audio.

The expected media path is:

```text
macOS Baresip/CoreAudio
  -> localhost:5070
  -> UE-A edge Kamailio + RTPengine
  -> UE-A uesimtun1
  -> gNB / UPF
  -> central RTPengine
  -> UPF / gNB
  -> UE-B uesimtun1
  -> Baresip echo
```

macOS must grant microphone access to the terminal application running
Baresip. The first native build downloads only the pinned `libre` v4.9.0
source dependency into `.build/baresip-macos`.

Useful commands:

```sh
make voip-logs
make capture
```

Useful Wireshark filters:

```text
sip
rtp
ip.addr == 10.46.0.2
ip.addr == 10.46.0.3
udp.port >= 49000 && udp.port <= 49999
```

This is a controlled VoNR-style lab, not a production IMS deployment. It does
not yet implement Cx/Diameter HSS integration, IMS-AKA in Baresip, IMS IPsec,
emergency calling, charging, or dynamic Rx/PCF media authorization. A static
5QI-1 PCC rule is installed for the RTP port range.

## Credits and licenses

This project packages and configures third-party open-source software. It is
not affiliated with or endorsed by the upstream projects.

- [Open5GS](https://github.com/open5gs/open5gs), primarily authored and
  maintained by Sukchan Lee and the Open5GS contributors. The vendored source
  is based on Open5GS v2.8.0, commit
  `b89625d2840e8dd9941bdd778d37aad66082f8b4`, and is licensed under the
  [GNU Affero General Public License v3.0](third_party/open5gs/LICENSE).
- [UERANSIM](https://github.com/aligungr/UERANSIM), authored by Ali Güngör
  and its contributors. The vendored source is based on commit
  `2a3ef81f189ca95d5c1996a28ed7af9734f5cfb4`. It is offered upstream under
  the [GNU Affero General Public License v3.0](third_party/UERANSIM/LICENSE)
  or a separate commercial license.
- [Kamailio](https://github.com/kamailio/kamailio), maintained by the Kamailio
  project contributors. The vendored source is based on commit
  `832dfe733fe6d5a342da499e9aa5dbafb9b887ab` (`6.2.0-dev1`) and is licensed
  under the terms included in
  [third_party/kamailio/COPYING](third_party/kamailio/COPYING).
- [Baresip](https://github.com/baresip/baresip), version 4.9.0-compatible
  source at commit `66c459e208bb85e4dade8ae802ebea2bb8c1e632`, licensed
  under the BSD 3-Clause license in
  [third_party/baresip/LICENSE](third_party/baresip/LICENSE).
- [RTPengine](https://github.com/sipwise/rtpengine), source at commit
  `71cceeed5a25a8cc15872c86e76245d323b06a61`, licensed under the terms
  included in [third_party/rtpengine/LICENSE](third_party/rtpengine/LICENSE).

The vendored Open5GS and UERANSIM trees contain local modifications made in
June 2026 for container builds, Alpine/musl compatibility, WebUI development,
and this lab configuration. Modified source is included under `third_party/`
so recipients can inspect and rebuild it.

Open5GS, UERANSIM, MongoDB, Alpine Linux, Ubuntu, Podman, Docker, Wireshark,
and other names are trademarks of their respective owners. Transitive
dependencies and container base images remain subject to their own copyright
notices and license terms.

The AGPL permits use, modification, and redistribution when its conditions
are followed. In particular, preserve copyright and license notices, identify
modified versions, provide Corresponding Source when distributing binaries,
and offer the modified source to users who interact with a modified AGPL
program over a network. See the complete license files linked above; this
summary is not legal advice.
