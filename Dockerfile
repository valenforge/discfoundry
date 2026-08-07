FROM ubuntu:24.04

ARG DEBIAN_FRONTEND=noninteractive

ENV JAVA_HOME="/usr/lib/jvm/default-java" \
    PATH="/opt/venv/bin:/usr/lib/jvm/default-java/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        software-properties-common \
    && add-apt-repository universe \
    && add-apt-repository multiverse \
    && add-apt-repository ppa:deadsnakes/ppa -y \
    && add-apt-repository ppa:heyarje/makemkv-beta -y \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        dbus \
        dbus-x11 \
        default-jre-headless \
        eject \
        ffmpeg \
        handbrake-cli \
        libnotify-bin \
        makemkv-bin \
        makemkv-oss \
        python3.14 \
        python3.14-venv \
        udev \
        util-linux \
    && python3.14 -m venv /opt/venv \
    && curl -LsSf https://astral.sh/uv/install.sh | sh \
    && install -m 0755 /root/.local/bin/uv /usr/local/bin/uv \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY LICENSE.md THIRD_PARTY_NOTICES.md ./
COPY src ./src
COPY LICENSE.md THIRD_PARTY_NOTICES.md /usr/share/doc/discfoundry/

ENV UV_PROJECT_ENVIRONMENT=/opt/venv

RUN uv sync --locked --no-dev --python /opt/venv/bin/python \
    && rm -rf /root/.cache/uv

RUN mkdir -p /data /run/user/1000

EXPOSE 8320

CMD ["discfoundry", "serve"]
