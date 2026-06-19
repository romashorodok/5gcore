FROM oven/bun:1.3.13

LABEL org.opencontainers.image.authors="Sukchan Lee <acetcom@gmail.com>"

COPY webui /usr/src/open5gs/webui

WORKDIR /usr/src/open5gs/webui
RUN bun install --frozen-lockfile && \
    bun run build

ADD https://github.com/ufoscout/docker-compose-wait/releases/download/2.9.0/wait /wait
RUN chmod +x /wait

CMD /wait && bun run start

EXPOSE 9999
