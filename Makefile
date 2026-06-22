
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
