"""Loads configuration from environment variables (and a local .env file)."""

import os
from functools import lru_cache

from dotenv import load_dotenv
from pydantic import BaseModel


class Settings(BaseModel, frozen=True):
    gemini_api_key: str
    gemini_model: str


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    load_dotenv()
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", "").strip()
    missing = [name for name, val in (("GEMINI_API_KEY", api_key), ("GEMINI_MODEL", model)) if not val]
    if missing:
        raise RuntimeError(f"Missing required env vars: {', '.join(missing)} (see .env.example)")
    return Settings(gemini_api_key=api_key, gemini_model=model)
