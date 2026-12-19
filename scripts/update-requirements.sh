#!/bin/sh
# Regenerates gaming_status_server/server/requirements.txt from requirements.in:
# exact versions, with the hashes of every published file, for Python 3.13 on
# Linux (the app's image). The image installs with --require-hashes, so a
# changed or tampered download fails the build.
#
# Needs uv (https://docs.astral.sh/uv/).
set -eu
cd "$(dirname "$0")/../gaming_status_server/server"
uv pip compile requirements.in \
    --python-version 3.13 \
    --python-platform linux \
    --generate-hashes \
    --no-header \
    --output-file requirements.txt
echo "Updated $(pwd)/requirements.txt"
