# syntax=docker/dockerfile:1.7

ARG APT_MIRROR=mirrors.tuna.tsinghua.edu.cn

FROM astral/uv:python3.12-bookworm-slim AS builder
ARG APT_MIRROR
WORKDIR /app
ENV UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_DEFAULT_INDEX="https://pypi.org/simple" \
    UV_COMPILE_BYTECODE=1 \
    UV_CACHE_DIR=/app/.cache/uv \
    CARGO_HOME=/usr/local/cargo \
    RUSTUP_HOME=/usr/local/rustup \
    PATH="/usr/local/cargo/bin:$PATH" \
    DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    UV_HTTP_TIMEOUT=120 \
    UV_LINK_MODE=copy

RUN if [ -n "${APT_MIRROR}" ] && [ "${APT_MIRROR}" != "deb.debian.org" ]; then \
        sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources; \
    fi && \
    apt-get update && \
    apt-get install -y --no-install-recommends build-essential curl ca-certificates pkg-config libssl-dev && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/* && \
    curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | \
        sh -s -- -y --profile minimal --default-toolchain 1.85.0 && \
    rustc --version && \
    cargo --version

COPY pyproject.toml uv.lock* ./
COPY src/submodule/arcade-helper/pyproject.toml src/submodule/arcade-helper/README.md ./src/submodule/arcade-helper/
# editable 安装只需包元数据；真实源码在运行阶段复制，避免源码更新重建依赖层。
RUN mkdir -p src/submodule/arcade-helper/src/arcade_helper && \
    touch src/submodule/arcade-helper/src/arcade_helper/__init__.py
RUN --mount=type=cache,target=/app/.cache/uv \
    uv sync --locked --no-dev --no-install-project && \
    rm -f /app/.venv/lib/python*/site-packages/nonebot_plugin_whateat_pic/menu_res/FZSJ-QINGCRJ.TTF \
          /app/.venv/lib/python*/site-packages/nonebot_plugin_whateat_pic/menu_res/menu_bg.jpg && \
    uvx pip-licenses \
        --python /app/.venv/bin/python \
        --format=json \
        --with-urls \
        --with-authors \
        --with-description \
        --output-file /app/DEPENDENCY_LICENSES.json

COPY scripts/python_package_sources.py /app/python_package_sources.py
RUN /app/.venv/bin/python /app/python_package_sources.py /app/uv.lock > /app/PYTHON_PACKAGE_SOURCES.json

FROM scratch AS dependency-licenses
COPY --from=builder /app/DEPENDENCY_LICENSES.json /DEPENDENCY_LICENSES.json
COPY --from=builder /app/PYTHON_PACKAGE_SOURCES.json /PYTHON_PACKAGE_SOURCES.json
COPY LICENSE THIRD_PARTY_NOTICES.md /
COPY LICENSES/ /LICENSES/

FROM astral/uv:python3.12-bookworm-slim AS source
COPY src /app/src
# 保持字体原路径，但独立复制为稳定层，避免代码更新时重复下载。
RUN mkdir -p /app/assets/plugins/chiffon_bot/shared/render_templates && \
    mv /app/src/plugins/chiffon_bot/shared/render_templates/fonts \
       /app/assets/plugins/chiffon_bot/shared/render_templates/

FROM astral/uv:python3.12-bookworm-slim
ARG APT_MIRROR

RUN if [ -n "${APT_MIRROR}" ] && [ "${APT_MIRROR}" != "deb.debian.org" ]; then \
        sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources; \
    fi && \
    apt-get update && \
    apt-get install -y --no-install-recommends \
        ca-certificates \
        ffmpeg \
        fontconfig \
        fonts-noto-cjk \
        fonts-noto-cjk-extra \
        fonts-noto-color-emoji \
        fonts-wqy-microhei \
        fonts-wqy-zenhei \
        freeglut3-dev \
        gosu \
        libsm6 \
        libxext6 \
        locales \
        tini \
        wget && \
    echo "en_US.UTF-8 UTF-8" > /etc/locale.gen && \
    echo "C.UTF-8 UTF-8" >> /etc/locale.gen && \
    locale-gen && \
    gosu nobody true && \
    command -v fc-cache && \
    fc-cache -fv && \
    mkdir -p /usr/share/doc/dreamrain-bot && \
    dpkg-query -W -f='${binary:Package}\t${Version}\t${source:Package}\t${source:Version}\n' \
        > /usr/share/doc/dreamrain-bot/DEBIAN_PACKAGE_SOURCES.tsv && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*

# 使用 ARG 让 UID/GID 可配置
ARG UID=1000
ARG GID=1001

ENV UID=${UID} \
    GID=${GID} \
    TZ=Asia/Shanghai \
    DEBIAN_FRONTEND=noninteractive \
    UV_COMPILE_BYTECODE=1 \
    UV_CACHE_DIR=/app/.cache/uv \
    PATH="/app/.venv/bin:$PATH" \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PYTHONIOENCODING=utf-8

# 创建用户和组
RUN if ! getent group "$GID" >/dev/null; then \
        groupadd -g "$GID" appuser; \
    fi && \
    useradd -m -u "$UID" -g "$GID" -s /bin/bash appuser

WORKDIR /app

# 复制文件
COPY --from=builder --chown=${UID}:${GID} /app/.venv /app/.venv

RUN mkdir -p /app/config /app/data /app/logs /app/.cache && \
    chown -R ${UID}:${GID} /app/config /app/data /app/logs /app/.cache

COPY --from=source --chown=${UID}:${GID} /app/assets/ /app/src/
COPY --from=source --chown=${UID}:${GID} /app/src/ /app/src/
COPY --chown=${UID}:${GID} scripts /app/scripts
COPY --chown=${UID}:${GID} bot.py /app/bot.py
COPY --chown=${UID}:${GID} LICENSE README.md THIRD_PARTY_NOTICES.md REUSE.toml /usr/share/doc/dreamrain-bot/
COPY LICENSES/ /usr/share/doc/dreamrain-bot/licenses/
COPY --from=builder --chown=${UID}:${GID} /app/DEPENDENCY_LICENSES.json /usr/share/doc/dreamrain-bot/DEPENDENCY_LICENSES.json
COPY --from=builder --chown=${UID}:${GID} /app/PYTHON_PACKAGE_SOURCES.json /usr/share/doc/dreamrain-bot/PYTHON_PACKAGE_SOURCES.json

# 复制并设置入口脚本
COPY entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh && \
    chown ${UID}:${GID} /app/entrypoint.sh

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "print('healthy')" || exit 1

EXPOSE 8080
ENTRYPOINT ["/usr/bin/tini", "--", "/app/entrypoint.sh"]
CMD ["uv", "run", "bot.py"]

# 将易变元数据放在最后，避免每次提交使依赖层缓存失效。
ARG IMAGE_SOURCE=""
ARG VCS_REF=""
ENV IMAGE_SOURCE="${IMAGE_SOURCE}" \
    VCS_REF="${VCS_REF}"
LABEL org.opencontainers.image.source="${IMAGE_SOURCE}" \
      org.opencontainers.image.description="DreamRain-Bot NoneBot2 container image" \
      org.opencontainers.image.revision="${VCS_REF}"
