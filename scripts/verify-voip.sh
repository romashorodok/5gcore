#!/bin/sh
set -eu

project="${COMPOSE_PROJECT_NAME:-5gcore}"
timeout_seconds="${VERIFY_TIMEOUT:-120}"
ue_a="${project}-ueransim-ue-1"
ue_b="${project}-ueransim-ue-b-1"
echo_ua="${project}-baresip-echo-1"
edge="${project}-ue-a-edge-1"
rtpengine="${project}-rtpengine-1"
mongo="${project}-mongodb-1"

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

wait_for "UE-A IMS tunnel" podman exec "$ue_a" ip link show uesimtun1
wait_for "UE-B IMS tunnel" podman exec "$ue_b" ip link show uesimtun1
wait_for "UE-A SIP edge" podman exec "$edge" pidof kamailio
wait_for "central RTPengine" podman exec "$rtpengine" nc -z 10.33.0.124 9901
wait_for "echo Baresip" podman exec "$echo_ua" pidof baresip

ue_a_ims_tunnel=$(podman exec "$ue_a" sh -c \
    "ip -4 -o address show | awk '\$4 ~ /^10\\.46\\./ {print \$2; exit}'")
ue_b_ims_tunnel=$(podman exec "$ue_b" sh -c \
    "ip -4 -o address show | awk '\$4 ~ /^10\\.46\\./ {print \$2; exit}'")
ue_a_ip=$(podman exec "$ue_a" sh -c \
    "ip -4 -o address show dev '$ue_a_ims_tunnel' | awk '{split(\$4,a,\"/\"); print a[1]}'")
ue_b_ip=$(podman exec "$ue_b" sh -c \
    "ip -4 -o address show dev '$ue_b_ims_tunnel' | awk '{split(\$4,a,\"/\"); print a[1]}'")

case "$ue_a_ip:$ue_b_ip" in
    10.46.*:10.46.*)
        ;;
    *)
        echo "Unexpected IMS addresses: UE-A=$ue_a_ip UE-B=$ue_b_ip" >&2
        exit 1
        ;;
esac

if [ "$ue_a_ip" = "$ue_b_ip" ]; then
    echo "Both UEs received the same IMS address" >&2
    exit 1
fi

podman exec "$ue_a" ping -I "$ue_a_ims_tunnel" -c 2 -W 3 10.33.0.120
podman exec "$ue_b" ping -I "$ue_b_ims_tunnel" -c 2 -W 3 10.33.0.120

wait_for "echo SIP registration" podman exec "$mongo" mongosh \
    'mongodb://admin:admin@127.0.0.1:27017/kamailio?authSource=admin' \
    --quiet --eval \
    'quit(db.location.countDocuments({username:"999700000000002"}) > 0 ? 0 : 1)'

echo "VoIP infrastructure verified."
echo "UE-A IMS address: $ue_a_ip"
echo "UE-B IMS address: $ue_b_ip"
echo "Run 'make voip-call', then dial: sip:999700000000002@ims.test"
