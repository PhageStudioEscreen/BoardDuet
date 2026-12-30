FROM ubuntu:22.04@sha256:9040fa528ca1bf83869d9572c53fa2047335e980ac5606774b369d3363d97591
LABEL org.opencontainers.image.source="https://github.com/PhageStudioEscreen/docker" \
      org.opencontainers.image.title="ESCREEN Ubuntu 22.04 development tools"
ENV LANG=C.UTF-8 LC_ALL=C.UTF-8 PYTHONDONTWRITEBYTECODE=1

RUN apt-get -o Acquire::Retries=3 update && \
    DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
        build-essential cmake pkg-config gcc-multilib g++-multilib \
        git ca-certificates curl wget file rsync unzip zip bzip2 xz-utils lz4 zstd cpio \
        bash bc bison flex gawk patch diffstat texinfo scons python3 python-is-python3 python2 \
        perl locales expect expect-dev fakeroot patchelf chrpath bsdmainutils device-tree-compiler \
        openssl libssl-dev libncurses-dev libelf-dev libgmp-dev libmpc-dev libmpfr-dev \
        libexpat1-dev zlib1g-dev liblz4-dev libyaml-dev libgnutls28-dev \
        python3-pyelftools python3-setuptools python3-dev swig u-boot-tools \
        bash-completion less nano procps \
        libsdl2-dev libdbus-1-dev libfreetype6-dev libpng-dev libjpeg-dev libasound2-dev \
        libavcodec-dev libavformat-dev libswscale-dev libavutil-dev libx11-dev \
        xvfb x11vnc pulseaudio pulseaudio-utils && \
    rm -rf /var/lib/apt/lists/*

# These are empty work directories. Projects and SDKs are provisioned at runtime.
RUN useradd -m -u 10001 -s /bin/bash builder && \
    mkdir -p /work/escreen /work/sdk /output /home/builder/rk3506 && \
    chown builder:builder /output /home/builder/rk3506
USER builder
WORKDIR /work/escreen
