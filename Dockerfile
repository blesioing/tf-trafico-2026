FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
        iproute2 iputils-ping iperf3 ethtool procps tcpdump jq \
    && rm -rf /var/lib/apt/lists/*

CMD ["sleep", "infinity"]