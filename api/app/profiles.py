"""Loads business profiles from YAML files.

A profile describes *who we are looking for*. Switching the business
(recruiting -> automation agency) means switching the profile, not the code.
"""
import os
from pathlib import Path
from typing import Any, Dict, List

import yaml

PROFILES_DIR = Path(os.getenv("PROFILES_DIR", Path(__file__).resolve().parents[2] / "profiles"))


class ProfileNotFound(Exception):
    pass


def list_profiles() -> List[str]:
    return sorted(p.stem for p in PROFILES_DIR.glob("*.yaml"))


def load_profile(name: str) -> Dict[str, Any]:
    path = PROFILES_DIR / f"{name}.yaml"
    if not path.is_file():
        raise ProfileNotFound(f"Profile '{name}' not found. Available: {', '.join(list_profiles())}")
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)
