# The Supervisor passes its own BUILD_FROM (an Alpine image), so the base
# image is named directly instead.
#
# Pinned by digest (the tag is for reading): a re-pushed tag can't change
# what's built. Bump the digest to pick up Python and Debian security fixes;
# Dependabot opens a pull request when it changes.
FROM python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    GSS_DATA_DIR=/data

WORKDIR /opt/server
# Installed exactly as locked, each file checked against its hash, from
# prebuilt wheels only. Run scripts/update-requirements.sh after changing
# requirements.in.
COPY server/requirements.txt ./
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements.txt
COPY server/gss ./gss

EXPOSE 8765 8097
CMD ["python", "-m", "gss"]
