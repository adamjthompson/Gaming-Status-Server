"""Gaming Status Server: remote game tracking for Gaming Status."""

# Keep in step with `version` in gaming_status_server/config.yaml
# (a test in tests/test_admin_app.py checks).
__version__ = "0.10.0"

# The Agent protocol version (see PROTOCOL.md). Bump only for changes an
# older client can't handle.
PROTOCOL_VERSION = 1
