"""Typed text must not pass as the seller's voice on a deployed agent."""
import pytest
from cryptography.fernet import Fernet

from livedeal.config import Settings
from livedeal.console_api import create_app

ROUTE = "/api/tasks/{task_id}/seller-speech"


def routes(**overrides) -> set[str]:
    settings = Settings(_env_file=None, token_enc_key=Fernet.generate_key().decode(), **overrides)
    return {route.path for route in create_app(settings, object(), object()).routes}


def test_the_injection_route_does_not_exist_by_default(monkeypatch):
    monkeypatch.delenv("ALLOW_SPEECH_INJECTION", raising=False)
    assert ROUTE not in routes()


@pytest.mark.parametrize("value, present", [("true", True), ("false", False)])
def test_the_scenario_runner_can_switch_it_on(monkeypatch, value, present):
    monkeypatch.setenv("ALLOW_SPEECH_INJECTION", value)
    assert (ROUTE in routes()) is present
