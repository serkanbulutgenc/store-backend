"""What the production settings accept and derive, as a server would load them."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

SHOWN = (
    "STOREFRONT_URL",
    "FRONTEND_ORIGIN",
    "CSRF_TRUSTED_ORIGINS",
    "HEADLESS_FRONTEND_URLS",
)


def load_production(**env):
    """Import the production settings in a clean process with only `env` set."""
    code = (
        "import json, config.settings.production as s;"
        f"print(json.dumps({{k: getattr(s, k) for k in {SHOWN!r}}}))"
    )
    return subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        cwd=ROOT,
        env={
            "PATH": os.environ["PATH"],
            "DJANGO_SECRET_KEY": "test",
            "DATABASE_URL": "postgres://u:p@localhost/db",
            "REDIS_URL": "redis://localhost:6379/0",
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
    )


def loaded(**env):
    result = load_production(**env)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.splitlines()[-1])


def refusal(**env):
    result = load_production(**env)
    assert result.returncode != 0, "production started"
    return result.stderr.splitlines()[-1]


@pytest.mark.parametrize(
    "address",
    [
        "https://localhost:3000",
        "https://shop.localhost",
        "https://localhost.",
        "https://127.0.0.1",
        "https://[::1]:3000",
        "http://auraagiyim.com",
        "auraagiyim.com",
    ],
)
def test_refuses_an_address_that_is_not_public_https(address):
    message = refusal(STOREFRONT_URL=address)

    assert "ImproperlyConfigured" in message
    assert "STOREFRONT_URL" in message


def test_refuses_a_development_sign_in_origin_and_names_it():
    message = refusal(DJANGO_FRONTEND_ORIGIN="http://localhost:3000")

    assert "ImproperlyConfigured" in message
    assert "DJANGO_FRONTEND_ORIGIN" in message


def assert_everything_uses(settings, origin):
    """Emails, sign-in links and CSRF trust all point at the one address."""
    assert settings["STOREFRONT_URL"] == origin
    assert settings["FRONTEND_ORIGIN"] == origin
    assert settings["CSRF_TRUSTED_ORIGINS"] == [origin]
    for link in settings["HEADLESS_FRONTEND_URLS"].values():
        assert link.startswith(f"{origin}/hesap/")


def test_defaults_to_the_shop_domain():
    assert_everything_uses(loaded(), "https://auraagiyim.com")


@pytest.mark.parametrize("name", ["STOREFRONT_URL", "DJANGO_FRONTEND_ORIGIN"])
def test_one_setting_is_enough(name):
    # An example file may leave the other one blank.
    env = {"STOREFRONT_URL": "", "DJANGO_FRONTEND_ORIGIN": ""}
    env[name] = "https://shop.example.com/"

    assert_everything_uses(loaded(**env), "https://shop.example.com")


def test_the_dev_stack_runs_on_a_local_address():
    settings = loaded(
        DJANGO_DEV_STACK="True",
        DJANGO_FRONTEND_ORIGIN="http://localhost:8080",
    )

    assert_everything_uses(settings, "http://localhost:8080")
