"""Pydantic request/response schemas for the HTTP API."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .enums import EdgeType, NodeType
from .services.auth import normalize_email
from .services.passwords import validate_password_policy


def _strip_required(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Значение не может быть пустым")
    return cleaned


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=10, max_length=128)

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        return normalize_email(value)

    @field_validator("display_name")
    @classmethod
    def _display_name(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("password")
    @classmethod
    def _password(cls, value: str) -> str:
        return validate_password_policy(value)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        return normalize_email(value)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=10, max_length=128)

    @field_validator("new_password")
    @classmethod
    def _new_password(cls, value: str) -> str:
        return validate_password_policy(value)


class WorkspaceMemberAdd(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    role: Literal["viewer", "member", "admin", "owner"] = "member"

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        return normalize_email(value)


class WorkspaceMemberUpdate(BaseModel):
    role: Literal["viewer", "member", "admin", "owner"]


class WorkspaceCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    query: str | None = Field(default=None, max_length=500)
    description: str | None = Field(default=None, max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=12)

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("tags")
    @classmethod
    def _tags(cls, value: list[str]) -> list[str]:
        return [tag.strip()[:40] for tag in value if tag and tag.strip()][:12]


class WorkspaceUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    query: str | None = Field(default=None, max_length=500)
    description: str | None = Field(default=None, max_length=2000)
    tags: list[str] | None = Field(default=None, max_length=12)

    @field_validator("title")
    @classmethod
    def _title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_required(value)

    @field_validator("tags")
    @classmethod
    def _tags(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return [tag.strip()[:40] for tag in value if tag and tag.strip()][:12]


class CrawlCreate(BaseModel):
    url: str = Field(min_length=4, max_length=2048)
    max_depth: int = Field(default=1, ge=0, le=10)
    max_pages: int = Field(default=12, ge=1, le=100)
    max_pages_per_domain: int = Field(default=8, ge=1, le=100)
    follow_external: bool = True
    request_delay_ms: int | None = Field(default=None, ge=0, le=30_000)

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        return _strip_required(value)


class ManualNodeCreate(BaseModel):
    type: NodeType
    title: str = Field(min_length=1, max_length=300)
    url: str | None = Field(default=None, max_length=2048)
    description: str | None = Field(default=None, max_length=4000)

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        return _strip_required(value)


class ManualEdgeCreate(BaseModel):
    from_node_id: str = Field(min_length=1, max_length=36)
    to_node_id: str = Field(min_length=1, max_length=36)
    type: EdgeType
    evidence_url: str = Field(min_length=4, max_length=2048)
    evidence_snippet: str | None = Field(default=None, max_length=1000)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)

    @field_validator("evidence_url")
    @classmethod
    def _evidence_url(cls, value: str) -> str:
        return _strip_required(value)


class EdgeUpdate(BaseModel):
    verification_status: Literal["confirmed", "unverified", "hypothesis", "rejected"]
    note: str | None = Field(default=None, max_length=500)


class EdgeBatchReviewRequest(BaseModel):
    edge_ids: list[str] = Field(min_length=1, max_length=200)
    status: Literal["confirmed", "unverified", "hypothesis", "rejected"] | None = None
    action: Literal["confirm", "reject", "comment"] | None = None
    comment: str | None = Field(default=None, max_length=1000)


class CrawlRerunRequest(BaseModel):
    url: str | None = Field(default=None, min_length=4, max_length=2048)
    urls: list[str] | None = Field(default=None, max_length=50)
    max_depth: int | None = Field(default=None, ge=0, le=10)
    max_pages: int | None = Field(default=None, ge=1, le=100)
    max_pages_per_domain: int | None = Field(default=None, ge=1, le=100)
    follow_external: bool | None = None
    request_delay_ms: int | None = Field(default=None, ge=0, le=30_000)

    @field_validator("url")
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        return _strip_required(value) if value is not None else None


class ScheduleUpsert(BaseModel):
    enabled: bool = True
    root_url: str | None = Field(default=None, min_length=4, max_length=2048)
    interval_minutes: int = Field(ge=15, le=43200)
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    max_depth: int = Field(default=1, ge=0, le=10)
    max_pages: int = Field(default=12, ge=1, le=100)
    max_pages_per_domain: int = Field(default=8, ge=1, le=100)
    follow_external: bool = True
    request_delay_ms: int | None = Field(default=None, ge=0, le=30_000)

    @field_validator("root_url")
    @classmethod
    def _root_url(cls, value: str | None) -> str | None:
        return _strip_required(value) if value is not None else None


class NoteCreate(BaseModel):
    node_id: str | None = Field(default=None, max_length=36)
    body: str = Field(min_length=1, max_length=8000)

    @field_validator("body")
    @classmethod
    def _body(cls, value: str) -> str:
        return _strip_required(value)


class NoteUpdate(BaseModel):
    body: str = Field(min_length=1, max_length=8000)

    @field_validator("body")
    @classmethod
    def _body(cls, value: str) -> str:
        return _strip_required(value)


class CollectionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        return _strip_required(value)


class CollectionItemAdd(BaseModel):
    node_id: str = Field(min_length=1, max_length=36)
    note: str | None = Field(default=None, max_length=1000)


class AIAnalyzeRequest(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    node_id: str = Field(min_length=1, max_length=36)
    save_note: bool = False


class AIRelationsRequest(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=36)
    node_id: str = Field(min_length=1, max_length=36)
    apply: bool = False


class ApiMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    detail: str
