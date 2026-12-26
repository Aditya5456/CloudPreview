"""Versioned application contract. Files are always read from a trusted location."""

import re
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,27}$")]
EnvKey = Annotated[str, Field(pattern=r"^[A-Z][A-Z_0-9]{0,63}$")]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Service(Model):
    context: str = "."
    port: int | None = Field(default=None, ge=1024, le=65535)
    ready: str = Field(default="/ready", pattern=r"^/[a-zA-Z0-9_/-]*$")
    command: list[str] = Field(default_factory=list, max_length=20)
    cpu: int = Field(default=300, ge=25, le=2000)
    memory: int = Field(default=192, ge=32, le=2048)
    env: dict[EnvKey, str] = {}
    secrets: dict[EnvKey, Name] = {}
    connects: list[Name] = []

    @model_validator(mode="after")
    def safe(self):
        if (
            not re.fullmatch(r"[a-zA-Z0-9_./-]+", self.context)
            or self.context.startswith("/")
            or ".." in PurePosixPath(self.context).parts
        ):
            raise ValueError("Build context must stay inside the repository")
        if any(
            x.startswith(("PREVIEW_", "KUBERNETES_")) or x in {"DATABASE_URL", "REDIS_URL", "PORT"}
            for x in self.env.keys() | self.secrets.keys()
        ):
            raise ValueError("Reserved variable")
        if any(re.search("PASSWORD|TOKEN|SECRET|PRIVATE_KEY", name) for name in self.env):
            raise ValueError("Use named secret references instead")
        return self


class App(Model):
    version: Literal[1] = 1
    name: Name
    services: dict[Name, Service] = Field(min_length=1, max_length=8)
    postgres: bool = False
    redis: bool = False
    migration: list[str] = []
    writer_barrier: bool = False
    strategy: Literal["blue-green", "in-place"] = "blue-green"
    data: Literal["fresh", "snapshot", "preserve"] = "fresh"
    access: Literal["github", "public", "password", "invite"] = "github"
    timeout: int = Field(default=90, ge=5, le=420)

    @model_validator(mode="after")
    def validate_app(self):
        if "web" not in self.services or not self.services["web"].port:
            raise ValueError("Exactly one web entry port is required")
        if any(r in self.services for r in ("db", "cache", "migrate", "copy", "seed")):
            raise ValueError("Reserved service name")
        if "api" in self.services and not self.services["api"].port:
            raise ValueError("API needs a port")
        allowed = (
            set(self.services)
            | ({"db"} if self.postgres else set())
            | ({"cache"} if self.redis else set())
        )
        if any(t not in allowed for v in self.services.values() for t in v.connects):
            raise ValueError("Dependency not enabled")
        if self.data != "fresh" and not self.postgres:
            raise ValueError("Data policies require PostgreSQL")
        if self.data == "preserve" and not self.writer_barrier:
            raise ValueError("Preservation requires the write barrier contract")
        if self.migration and not self.postgres:
            raise ValueError("Migrations require PostgreSQL")
        return self

    @property
    def shape(self):
        return (
            "Multi-service"
            if len(self.services) > 1 or self.redis
            else ("Web + PostgreSQL" if self.postgres else "Web")
        )


class Policy(Model):
    max_previews: int = Field(default=3, ge=1, le=100)
    cpu: int = Field(default=5000, ge=300, le=64000)
    memory: int = Field(default=4096, ge=256, le=131072)
    storage: int = Field(default=4096, ge=512, le=102400)
    total_memory: int = Field(default=6144, ge=256)
    total_cpu: int = Field(default=9000, ge=300)
    total_storage: int = Field(default=12288, ge=512)
    allowed_secrets: list[Name] = []
    image_pull_secret: bool = False
    bind_controller: bool = False
    external: Literal["approval", "disabled"] = "approval"
    isolation: Literal["sandbox", "dedicated"] = "sandbox"
    target: Literal["local", "shared", "external"] = "local"
    runtime: Name = "gvisor"
    verified_cluster_uid: str = ""
    allow_public: bool = True

    @property
    def quota(self):
        return {
            "limits.cpu": f"{self.cpu}m",
            "limits.memory": f"{self.memory}Mi",
            "pods": "32",
            "requests.storage": f"{self.storage}Mi",
            "persistentvolumeclaims": "4",
            "services": "24",
        }


def load(path, model=App):
    value = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return model.model_validate(value)


def demand(app):
    services = list(app.services.values())
    return {
        "memory": sum(x.memory for x in services) + 384 * app.postgres + 128 * app.redis,
        "cpu": sum(x.cpu for x in services) + 500 * app.postgres + 200 * app.redis,
        "storage": 1024 * int(app.postgres),
    }


def admission(policy, app, states, key):
    """Check worst case before creating resources. Reserve update capacity."""
    if app.access == "public" and not policy.allow_public:
        raise ValueError("Public previews disabled")
    for svc in app.services.values():
        if set(svc.secrets.values()) - set(policy.allowed_secrets):
            raise ValueError("Unapproved secret reference")
    d = demand(app)
    others = [s for s in states if s["key"] != key and s.get("uid")]
    old = next((s.get("reserve", {}) for s in states if s["key"] == key), {})
    peak = {}
    for field, n in d.items():
        extra = (
            old.get(field, n)
            if app.strategy == "blue-green"
            else min(old.get(field, n), {"cpu": 700, "memory": 512, "storage": 1024}[field])
        )
        peak[field] = n + max(extra, n if app.strategy == "blue-green" else 0)
        if field != "storage" and app.postgres:
            peak[field] += 300 if field == "cpu" else 256
        if peak[field] > min(getattr(policy, field), getattr(policy, "total_" + field)):
            raise ValueError(f"Request exceeds {field} budget, including rollout capacity")
    if len(others) >= policy.max_previews:
        return False
    for field, n in d.items():
        used = sum(
            max((s.get("reserve") or {}).get(field, 0), (s.get("pending_demand") or {}).get(field, 0))
            for s in others
        )
        spare = max([peak[field] - n] + [s.get("spare", {}).get(field, 0) for s in others])
        if used + n + spare > getattr(policy, "total_" + field):
            return False
    return {k: peak[k] - d[k] for k in peak}
