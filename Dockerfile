# ---------- builder: qi (NAOqi) python bindings ----------
FROM python:3.13-slim AS builder

ARG QI_REPOSITORY="https://github.com/aldebaran/libqi.git"
ARG QI_VERSION="4.0.5"

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        cmake \
        libpython3-dev \
        patchelf \
        git \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir --upgrade \
        pip \
        "conan>=2.0.0,<3.0.0" \
        "cmake>=3.23" \
        build \
        auditwheel \
    && conan profile detect --force

WORKDIR /tmp

RUN git clone --depth 1 --branch "qi-framework-v${QI_VERSION}" "${QI_REPOSITORY}" /tmp/libqi \
    && conan export /tmp/libqi --version "${QI_VERSION}"

RUN git clone --depth 1 https://github.com/aldebaran/libqi-python.git /tmp/libqi-python

WORKDIR /tmp/libqi-python

RUN conan install . \
    --build=missing \
    -c tools.build:skip_test=true

RUN python -m build \
    --config-setting "cmake.define.CMAKE_TOOLCHAIN_FILE=${PWD}/build/linux-x86_64-gcc-release/generators/conan_toolchain.cmake"

RUN auditwheel repair \
    --strip \
    --plat auto \
    dist/qi-*.whl

# ---------- deps: python dependencies shared by dev and production ----------
FROM python:3.13-slim AS deps

COPY --from=builder /tmp/libqi-python/wheelhouse /tmp/wheelhouse
COPY requirements.txt /tmp/requirements.txt

RUN pip install --no-cache-dir /tmp/wheelhouse/qi-*.whl -r /tmp/requirements.txt \
    && rm -rf /tmp/wheelhouse /tmp/requirements.txt

# ---------- dev: image used by the dev container ----------
FROM deps AS dev

ARG USERNAME=dev
ARG USER_UID=1000
ARG USER_GID=1000
ARG OPENCODE_VERSION=2.4.6

RUN apt-get update \
    && apt-get install -y --no-install-recommends git sudo curl \
    && rm -rf /var/lib/apt/lists/*

# Test-only dependencies (pytest). Kept out of the production stage below.
COPY requirements-dev.txt /tmp/requirements-dev.txt
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements-dev.txt \
    && rm /tmp/requirements-dev.txt

RUN groupadd --gid "${USER_GID}" "${USERNAME}" \
    && useradd --uid "${USER_UID}" --gid "${USER_GID}" --create-home --shell /bin/bash "${USERNAME}" \
    && echo "${USERNAME} ALL=(ALL) NOPASSWD:ALL" > "/etc/sudoers.d/${USERNAME}" \
    && chmod 0440 "/etc/sudoers.d/${USERNAME}"

RUN curl -fsSL -o /tmp/opencode.tar.gz \
        "https://github.com/anomalyco/opencode/releases/download/v${OPENCODE_VERSION}/opencode-linux-x64.tar.gz" \
    && tar -xzf /tmp/opencode.tar.gz -C /usr/local/bin \
    && chmod +x /usr/local/bin/opencode \
    && rm /tmp/opencode.tar.gz

ENV PYTHONUNBUFFERED=1 \
    XDG_DATA_HOME=/home/$USERNAME/.opencode/data \
    XDG_CONFIG_HOME=/home/$USERNAME/.opencode/config

# Pre-create the state dirs owned by USERNAME. Docker copies this ownership into an
# empty named volume mounted at /home/$USERNAME/.opencode, otherwise the volume target
# would be root-owned and opencode could not write its db/config. .local/.cache must
# be owned too, otherwise "pip install --user" and other tooling fail with EACCES.
RUN install -d \
        -o "${USERNAME}" -g "${USER_GID}" \
        "/home/${USERNAME}/.local" \
        "/home/${USERNAME}/.local/share" \
        "/home/${USERNAME}/.local/state" \
        "/home/${USERNAME}/.cache" \
        "/home/${USERNAME}/.opencode" \
        "${XDG_DATA_HOME}" \
        "${XDG_CONFIG_HOME}"

USER $USERNAME
RUN opencode --version  # smoke test: the binary must run as the runtime user

WORKDIR /workspace/nao-agent
CMD ["/bin/bash"]

# ---------- production: robot agent service ----------
FROM deps AS production

ARG USERNAME=nao
ARG USER_UID=1000
ARG USER_GID=1000

RUN apt-get update \
    && apt-get install -y --no-install-recommends openssh-client \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --gid "${USER_GID}" "${USERNAME}" \
    && useradd --uid "${USER_UID}" --gid "${USER_GID}" --create-home --shell /bin/bash "${USERNAME}"

COPY python /app/python

RUN mkdir -p /app/data \
    && echo '{}' > /app/data/known_hosts.json \
    && chown -R ${USERNAME}:${USERNAME} /app/data

WORKDIR /app/python
USER $USERNAME

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/python

ENTRYPOINT ["python", "main.py"]