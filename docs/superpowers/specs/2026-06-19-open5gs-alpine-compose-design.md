# Open5GS Alpine Docker Compose Deployment Design

## Goal

Provide a ready-to-run, bridge-networked Docker Compose deployment of the
Open5GS 5G core built from the source tree at `third_party/open5gs`.

The deployment will use one shared Alpine-based Open5GS image and run each
network function as a separate container. It will work with Docker Compose and
remain compatible with `podman compose`.

## Scope

The deployment includes:

- MongoDB
- NRF
- SCP
- AMF
- SMF
- UPF
- AUSF
- UDM
- UDR
- PCF
- NSSF
- BSF

The WebUI, 4G EPC services, SEPP roaming configuration, subscriber
provisioning UI, and production TLS are outside this change.

## Images and Build

### Open5GS image

A root-level multi-stage Dockerfile will build Open5GS from
`third_party/open5gs`.

The builder stage will:

- Use a pinned Alpine release.
- Install the compiler, Meson, Ninja, Linux headers, and Open5GS development
  dependencies.
- Copy the vendored Open5GS source into the build context.
- Configure a release build with an installation prefix under `/opt/open5gs`.
- Build and install Open5GS into a staging directory.

The runtime stage will:

- Use the same pinned Alpine release to avoid musl ABI mismatches.
- Install only runtime libraries and networking utilities.
- Copy the staged installation from the builder.
- Create writable log and runtime directories.
- Include a small entrypoint that validates the requested daemon and launches
  it in the foreground with its service-specific configuration.

All core service containers will use this same image. Compose will override the
daemon name and configuration file for each service.

### MongoDB image

MongoDB will use:

`docker.io/library/mongo:8.2.11-noble`

It will retain the existing maximum resource limits:

- Memory: 1 GiB
- CPU: 2 cores

MongoDB data will be stored in a named volume. UDR and PCF will connect using
the Compose service name and configured root credentials. Their URI will set
`authSource=admin`, because the root user is created in MongoDB's `admin`
database while Open5GS uses the `open5gs` database.

## Network Architecture

The deployment will use Docker bridge networks rather than host networking.
Static addresses will be assigned because Open5GS configuration requires each
daemon to bind to addresses present in its own container.

Two networks will separate control and access/user-plane traffic:

- `core`: SBI, PFCP, MongoDB, and internal service communication.
- `ran`: external gNB-facing NGAP and GTP-U traffic.

AMF will attach to both networks and expose NGAP/SCTP port `38412`.
UPF will attach to both networks and expose GTP-U/UDP port `2152`.
Other network functions will attach only to `core`.

Published host ports make AMF and UPF reachable from a gNB through the Docker
host. The generated configuration will bind NGAP and GTP-U to each container's
`ran` address, while service-to-service endpoints use static `core` addresses.

The default address plan will avoid the UE subnet:

- `core`: `10.33.0.0/24`
- `ran`: `10.34.0.0/24`
- UE IPv4 pool: `10.45.0.0/16`
- UE IPv6 pool: `2001:db8:cafe::/48`

## Default 5G Lab Configuration

The checked-in configuration will be immediately usable as a lab baseline:

- MCC: `999`
- MNC: `70`
- TAC: `1`
- SST: `1`
- AMF NGAP: port `38412/SCTP`
- UPF GTP-U: port `2152/UDP`
- PFCP: port `8805/UDP`
- SBI: port `7777/TCP`

Each configuration file will reference the static address of the corresponding
container. UDR and PCF will use the MongoDB service hostname and authenticated
connection URI.

The values will be explicit in checked-in configuration files. Operators can
replace them for a real PLMN without rebuilding the image.

## Container Lifecycle

Each network function will run one Open5GS daemon as PID 1 in the foreground.
Containers will use `restart: unless-stopped`.

Health checks will verify service-specific listening ports where practical.
MongoDB will have an authenticated readiness check. Compose dependencies will
use health conditions for MongoDB and NRF where supported, but Open5GS retry
behavior and restart policies remain the primary recovery mechanism because
Compose startup ordering does not guarantee distributed-service readiness.

Logs will be written to standard output/error where Open5GS supports it.
Configuration will avoid relying on persistent log files inside containers.

## UPF Networking

UPF requires:

- `NET_ADMIN`
- `/dev/net/tun`
- IPv4 and IPv6 forwarding sysctls

An idempotent UPF startup script will create and configure `ogstun` inside the
UPF container:

- `10.45.0.1/16`
- `2001:db8:cafe::1/48`

The script will enable forwarding and then start `open5gs-upfd`. It will fail
with a clear error if the TUN device or required capability is unavailable.

NAT rules are host/environment-specific. The deployment will configure the
container-side TUN interface and forwarding needed by Open5GS, while documenting
the host forwarding/NAT requirement for UE internet access.

## Files to Add or Change

- `Dockerfile`: shared multi-stage Alpine Open5GS build.
- `.dockerignore`: restrict build context and remove generated/unneeded files.
- `docker-compose.yaml`: MongoDB plus all 5G core services, networks, volumes,
  health checks, capabilities, and published ports.
- `docker/open5gs/entrypoint.sh`: generic daemon launcher.
- `docker/open5gs/upf-entrypoint.sh`: TUN setup and UPF launcher.
- `config/open5gs/*.yaml`: container-specific 5G core configuration.
- `README.md`: build, startup, gNB endpoint, verification, PLMN customization,
  and UE forwarding/NAT instructions.

## Error Handling

Entrypoints will use strict shell behavior and executable/configuration
validation. Missing configuration, unsupported daemon names, unavailable TUN,
or insufficient privileges will terminate the affected container with a useful
message.

No secrets will be embedded in the Open5GS image. Compose will provide the
initial MongoDB credentials and the matching database URI. The checked-in
credentials are lab defaults and will be documented as values that must be
changed outside isolated development.

## Verification

Implementation verification will include:

1. Render the configuration with `podman compose config`.
2. Build the shared image using Compose.
3. Inspect the runtime image to confirm all required 5G daemon binaries exist.
4. Start MongoDB and the control-plane services.
5. Confirm all containers remain running and health checks succeed.
6. Confirm UDR and PCF connect to MongoDB without authentication errors.
7. Confirm NRF registration for the SBI network functions.
8. Start UPF and verify `ogstun`, assigned UE subnets, and forwarding state.
9. Confirm AMF listens on `38412/SCTP` and UPF listens on `2152/UDP`.
10. Stop and recreate the deployment to verify repeatable startup.

If the local Podman virtual machine cannot expose `/dev/net/tun` or apply the
required networking features, image/build/configuration verification will still
run locally, and the limitation will be reported separately from Docker Engine
compatibility.
