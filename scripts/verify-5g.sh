#!/bin/sh
set -eu

compose_project="${COMPOSE_PROJECT_NAME:-5gcore}"
ue="${compose_project}-ueransim-ue-1"
gnb="${compose_project}-ueransim-gnb-1"
upf="${compose_project}-upf-1"
amf="${compose_project}-amf-1"
timeout_seconds="${VERIFY_TIMEOUT:-90}"

wait_for() {
    description="$1"
    shift
    elapsed=0

    until "$@" >/dev/null 2>&1; do
        if [ "$elapsed" -ge "$timeout_seconds" ]; then
            echo "Timed out waiting for $description" >&2
            return 1
        fi
        sleep 2
        elapsed=$((elapsed + 2))
    done
}

wait_for "AMF" podman exec "$amf" nc -z 10.33.0.30 7777
wait_for "UERANSIM gNB" podman exec "$gnb" pidof nr-gnb
wait_for "UE PDU-session tunnel" podman exec "$ue" ip link show dev uesimtun0
wait_for "UE IMS PDU-session tunnel" podman exec "$ue" ip link show dev uesimtun1
wait_for "UPF tunnel" podman exec "$upf" ip link show dev ogstun

ue_address="$(podman exec "$ue" ip -4 -o address show dev uesimtun0 |
    awk '{print $4}' | cut -d/ -f1)"

case "$ue_address" in
    10.45.*)
        ;;
    *)
        echo "Unexpected or missing UE address: ${ue_address:-<none>}" >&2
        exit 1
        ;;
esac

podman exec "$upf" iptables -t nat -C POSTROUTING \
    -s 10.45.0.0/16 -j MASQUERADE
if podman exec "$upf" iptables -t nat -C POSTROUTING \
        -s 10.46.0.0/16 -j MASQUERADE >/dev/null 2>&1; then
    echo "IMS DNN must not be masqueraded" >&2
    exit 1
fi
podman exec "$ue" ping -I uesimtun0 -c 4 -W 3 8.8.8.8
podman exec "$ue" ping -I uesimtun1 -c 2 -W 3 10.33.0.120

echo "5G paths verified: internet DNN and local IMS DNN -> P-CSCF 10.33.0.120"
