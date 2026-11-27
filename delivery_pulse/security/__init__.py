"""Secure secret management abstraction backed by Google Cloud Secret Manager."""

from delivery_pulse.security.secrets import SecretProvider, get_secret_provider

__all__ = ["SecretProvider", "get_secret_provider"]
