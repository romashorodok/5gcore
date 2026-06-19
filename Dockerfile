# syntax=docker/dockerfile:1

ARG ALPINE_VERSION=3.22

FROM docker.io/library/alpine:${ALPINE_VERSION} AS builder

RUN apk add --no-cache \
        alpine-sdk \
        bash \
        bison \
        bsd-compat-headers \
        cmake \
        curl-dev \
        flex \
        git \
        gnutls-dev \
        libgcrypt-dev \
        libidn-dev \
        libmicrohttpd-dev \
        linux-headers \
        lksctp-tools-dev \
        meson \
        mongo-c-driver-dev \
        nghttp2-dev \
        openssl-dev \
        python3 \
        talloc-dev \
        yaml-dev

WORKDIR /src/open5gs
COPY third_party/open5gs/ ./

RUN meson setup build \
        --buildtype=release \
        --prefix=/opt/open5gs \
        --sysconfdir=/etc \
        --localstatedir=/var \
    && meson compile -C build \
        open5gs-nrfd \
        open5gs-scpd \
        open5gs-amfd \
        open5gs-smfd \
        open5gs-upfd \
        open5gs-ausfd \
        open5gs-udmd \
        open5gs-udrd \
        open5gs-pcfd \
        open5gs-nssfd \
        open5gs-bsfd \
    && mkdir -p /staging/opt/open5gs/bin /staging/opt/open5gs/lib \
    && for daemon in \
        open5gs-nrfd open5gs-scpd open5gs-amfd open5gs-smfd open5gs-upfd \
        open5gs-ausfd open5gs-udmd open5gs-udrd open5gs-pcfd \
        open5gs-nssfd open5gs-bsfd; do \
        path="$(find build/src -type f -name "${daemon}" -print -quit)"; \
        test -n "${path}"; \
        cp "${path}" /staging/opt/open5gs/bin/; \
    done \
    && find build \( -type f -o -type l \) -name '*.so*' -exec sh -c \
        'for lib do cp -L "$lib" "/staging/opt/open5gs/lib/$(basename "$lib")"; done' \
        sh {} +

FROM docker.io/library/alpine:${ALPINE_VERSION} AS runtime

RUN apk add --no-cache \
        ca-certificates \
        curl \
        gnutls \
        iproute2 \
        iptables \
        libcurl \
        libgcrypt \
        libidn \
        libmicrohttpd \
        libstdc++ \
        lksctp-tools \
        mongo-c-driver \
        nghttp2-libs \
        openssl \
        talloc \
        tcpdump \
        yaml \
    && mkdir -p /etc/open5gs /var/log/open5gs /var/run/open5gs

COPY --from=builder /staging/opt/open5gs /opt/open5gs
COPY docker/open5gs/entrypoint.sh /usr/local/bin/open5gs-entrypoint
COPY docker/open5gs/upf-entrypoint.sh /usr/local/bin/open5gs-upf-entrypoint

ENV PATH="/opt/open5gs/bin:${PATH}" \
    LD_LIBRARY_PATH="/opt/open5gs/lib"

ENTRYPOINT ["/usr/local/bin/open5gs-entrypoint"]
CMD ["nrf"]
