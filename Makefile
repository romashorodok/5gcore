
all:
	podman compose -f docker-compose.yaml -f docker-compose.macos.yaml up

ping:
	podman exec 5gcore-ueransim-ue-1 ping -I uesimtun0 8.8.8.8

verify:
	./scripts/verify-5g.sh

capture:
	./scripts/capture-5g.sh 30

ims:
	podman compose -f docker-compose.yaml -f docker-compose.macos.yaml up -d --build ims-dns kamailio-init scscf icscf pcscf

ims-logs:
	podman compose -f docker-compose.yaml -f docker-compose.macos.yaml logs -f pcscf icscf scscf

ims-delete-subscriber:
	./scripts/delete-ims-subscriber.sh

baresip-macos:
	./scripts/build-baresip-macos.sh

voip:
	podman compose -f docker-compose.yaml -f docker-compose.macos.yaml build rtpengine ims-dns pcscf baresip-echo
	podman compose -f docker-compose.yaml -f docker-compose.macos.yaml up -d --no-build rtpengine ims-dns kamailio-init scscf icscf pcscf subscriber-init ueransim-gnb ueransim-ue ue-a-rtpengine ue-a-edge ueransim-ue-b baresip-echo

voip-call: baresip-macos
	./scripts/run-baresip-macos.sh

pyvnet-bridge:
	python3 examples/baresip_pyvnet_bridge.py

pyvnet-wireshark:
	./scripts/open-pyvnet-wireshark.sh

pyvnet-call: baresip-macos
	./scripts/run-baresip-pyvnet.sh

voip-logs:
	podman compose -f docker-compose.yaml -f docker-compose.macos.yaml logs -f pcscf scscf rtpengine ue-a-edge ue-a-rtpengine baresip-echo

verify-voip:
	./scripts/verify-voip.sh
