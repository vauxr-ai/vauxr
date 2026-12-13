# A small, one-shot target: no application or speech dependencies required.
FROM python:3.12-slim AS storage-init
COPY docker/init-storage.py /usr/local/bin/init-storage.py
CMD ["python", "/usr/local/bin/init-storage.py"]

FROM node:22-alpine AS web-build
WORKDIR /app
COPY package.json package-lock.json LICENSE NOTICE ./
COPY packages/sdk/package.json packages/sdk/
COPY web-client/package.json web-client/
RUN npm ci
COPY packages/sdk/ packages/sdk/
COPY web-client/ web-client/
RUN npm run build

FROM python:3.12-slim AS build
WORKDIR /app
RUN pip install --no-cache-dir --upgrade pip build
COPY pyproject.toml README.md ./
COPY src/ ./src/
# Only the official release workflow supplies this marker. Normal source builds
# remain custom; runtime environment/version strings cannot assert a release.
ARG VAUXR_RELEASE_TAG=""
ARG VAUXR_VERSION=""
RUN python -c 'import json, os, pathlib; p=pathlib.Path("src/vauxr/telemetry"); tag=os.environ.get("VAUXR_RELEASE_TAG", ""); allowed=json.loads((p/"v1.policy.json").read_text())["released_versions"]; (p/"release.json").write_text(json.dumps({"source":"github-release" if tag in allowed else "custom", "version":tag if tag in allowed else "custom"}))'
RUN if [ -n "$VAUXR_VERSION" ]; then \
      SETUPTOOLS_SCM_PRETEND_VERSION_FOR_VAUXR="$VAUXR_VERSION" pip wheel --no-cache-dir --no-deps -w /wheels .; \
    else \
      pip wheel --no-cache-dir --no-deps -w /wheels .; \
    fi

FROM python:3.12-slim
WORKDIR /app
ARG VAUXR_EXTRAS=realtime,acme
# Pin numeric uid/gid to match the Alpine `vauxr` user from the previous
# Node image. Without this, an existing /data volume (owned by uid 100)
# becomes unwritable after the rewrite, preventing persisted routing and
# enrollment/lifecycle updates.
RUN groupadd --system --gid 101 vauxr && useradd --system --uid 100 --gid vauxr vauxr
# Pipecat imports OpenCV even for audio-only WebRTC; skip its libraries in ACME-only builds.
RUN case ",${VAUXR_EXTRAS}," in *,realtime,*) \
      apt-get update \
      && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libxcb1 libxext6 libsm6 \
      && rm -rf /var/lib/apt/lists/* ;; \
    esac
COPY pyproject.toml README.md ./
COPY --from=build /wheels /wheels
# Release and default builds include WebRTC and opt-in ACME. Use
# --build-arg VAUXR_EXTRAS=acme for a smaller image without WebRTC.
RUN pip install --no-cache-dir "$(ls /wheels/*.whl)[${VAUXR_EXTRAS}]"
# Pipecat's sentence tokenizer needs NLTK data only in realtime builds.
RUN case ",${VAUXR_EXTRAS}," in *,realtime,*) \
      python -m nltk.downloader -d /usr/share/nltk_data punkt punkt_tab ;; \
    esac
COPY --from=web-build /app/web-client/dist ./web-client/dist
RUN mkdir -p /config /data && chown vauxr:vauxr /config /data
ENV VAUXR_DATA_DIR=/data
RUN chown vauxr:vauxr /app
USER vauxr
EXPOSE 8765
EXPOSE 8080
EXPOSE 8443
CMD ["python", "-m", "vauxr"]
