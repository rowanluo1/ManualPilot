"""Explicit application profile, distinct from the immutable research baseline."""
import hashlib
import json
from pathlib import Path

import yaml

RESOURCES = Path(__file__).parent / "resources"
VOCABULARY_NAME = "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"
VOCABULARY_SHA256 = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def application_config(resources=None):
    resources = Path(resources) if resources is not None else RESOURCES
    config_path = resources / "application_v1.yaml"
    lock_path = resources / "application_v1.lock.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    expected_files = {"application_v1.yaml", "tokenizer/" + VOCABULARY_NAME}
    if lock.get("config_id") != "manualpilot_application_v1" or set(lock.get("files", {})) != expected_files:
        raise RuntimeError("Unexpected application configuration lock")
    for name, expected in lock["files"].items():
        if digest(resources / name) != expected:
            raise RuntimeError("Application resource checksum mismatch: " + name)
    if lock["files"]["tokenizer/" + VOCABULARY_NAME] != VOCABULARY_SHA256:
        raise RuntimeError("Unexpected application tokenizer vocabulary")
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if config.get("baseline_id") != lock["config_id"]:
        raise RuntimeError("Application configuration identity mismatch")
    return config, {
        # Existing output schemas retain these three names. Their identity is explicitly the application config.
        "baseline_id": config["baseline_id"], "baseline_yaml_sha256": digest(config_path),
        "baseline_lock_sha256": digest(lock_path), "baseline_verified": False,
        "configuration_verified": True, "profile": "standalone",
        "configuration_scope": "versioned_application_not_frozen_research_baseline",
        "research_baseline_origin": config["derived_from"],
    }


def bind_data_directory(directory, provenance):
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    marker = directory / "runtime-profile.json"
    expected = {k: provenance[k] for k in ("profile", "baseline_id", "baseline_yaml_sha256", "baseline_lock_sha256")}
    if not marker.exists():
        if (directory / "tasks.sqlite3").exists() or (directory / "uploads/uploads.sqlite3").exists():
            raise RuntimeError("Existing unbound application data; choose a new standalone data directory")
        try:
            with marker.open("x", encoding="utf-8") as stream:
                json.dump(expected, stream, indent=2)
        except FileExistsError:
            pass
    if json.loads(marker.read_text(encoding="utf-8")) != expected:
        raise RuntimeError("Data directory belongs to a different profile/configuration; use a new directory")
    return directory
