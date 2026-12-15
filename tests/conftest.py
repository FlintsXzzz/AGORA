import os

# Set dummy env vars for testing before any app modules are imported
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["NVIDIA_API_KEY"] = "dummy-key-for-testing"
# The engine is fail-closed without AI_ENGINE_TOKEN; the existing suite
# exercises the open local-dev mode, so opt in explicitly (set before
# main.py is imported).
os.environ["AI_ENGINE_ALLOW_INSECURE"] = "1"
