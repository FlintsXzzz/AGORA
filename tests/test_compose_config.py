"""Static checks on compose.yaml for the audit hardening.

Text-based on purpose: the test suite has no YAML dependency.
"""

import re
from pathlib import Path

COMPOSE = (Path(__file__).resolve().parents[1] / "compose.yaml").read_text()


def test_engine_port_published_on_loopback_only():
    assert '"127.0.0.1:8000:8000"' in COMPOSE
    assert not re.search(r'"8000:8000"', COMPOSE)


def test_no_empty_token_default_override():
    # `AI_ENGINE_TOKEN: ${AI_ENGINE_TOKEN:-}` in `environment:` silently
    # overrides env_file with an empty value when the host var is unset.
    assert "${AI_ENGINE_TOKEN:-}" not in COMPOSE


def test_engine_reads_token_from_env_file_only():
    engine_block = COMPOSE.split("\n  ai-engine:", 1)[1].split("\n  postgres:", 1)[0]
    assert "env_file:" in engine_block
    assert not re.search(r"^\s+AI_ENGINE_TOKEN:", engine_block, re.M)


def test_debug_inspector_is_loopback_only():
    assert "--inspect=127.0.0.1:9229" in COMPOSE
    assert '"127.0.0.1:9229:9229"' in COMPOSE
    assert "0.0.0.0:9229" not in COMPOSE
