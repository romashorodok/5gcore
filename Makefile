
all:
	podman compose -f docker-compose.yaml -f docker-compose.macos.yaml up

ping:
	podman exec 5gcore-ueransim-ue-1 ping -I uesimtun0 8.8.8.8

verify:
	./scripts/verify-5g.sh

capture:
	./scripts/capture-5g.sh 30
