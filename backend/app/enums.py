"""Domain vocabulary shared by models, services and API schemas."""

from enum import StrEnum


class NodeType(StrEnum):
    PAGE = "PAGE"
    DOMAIN = "DOMAIN"
    WEBSITE = "WEBSITE"
    TOPIC = "TOPIC"
    PROJECT = "PROJECT"
    ORGANIZATION = "ORGANIZATION"
    COMMUNITY = "COMMUNITY"
    PERSON = "PERSON"
    # CLUSTER exists only in aggregated graph views, never in the database.
    CLUSTER = "CLUSTER"


class EdgeType(StrEnum):
    LINKS_TO = "LINKS_TO"
    SAME_DOMAIN = "SAME_DOMAIN"
    MENTIONS = "MENTIONS"
    ABOUT = "ABOUT"
    AUTHORED_BY = "AUTHORED_BY"
    REFERENCES = "REFERENCES"
    RELATED_TO = "RELATED_TO"
    HYPOTHESIS = "HYPOTHESIS"


class VerificationStatus(StrEnum):
    CONFIRMED = "confirmed"
    UNVERIFIED = "unverified"
    HYPOTHESIS = "hypothesis"
    REJECTED = "rejected"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    FETCHED = "fetched"
    SKIPPED = "skipped"
    ERROR = "error"


class WorkspaceNodeRole(StrEnum):
    SEED = "seed"
    DISCOVERED = "discovered"
    SAVED = "saved"
    MANUAL = "manual"


class WorkspaceRole(StrEnum):
    """Workspace-scoped authorization roles (least privilege to most)."""

    VIEWER = "viewer"
    MEMBER = "member"
    ADMIN = "admin"
    OWNER = "owner"


class SourceKind(StrEnum):
    CRAWL = "crawl"
    MANUAL_URL = "manual_url"
    SEARCH = "search"
    AI = "ai"
    DEMO = "demo"


class DetectionMethod(StrEnum):
    HTML_ANCHOR = "html_anchor"
    REDIRECT = "redirect"
    STRUCTURAL = "structural"
    MANUAL = "manual"
    SEARCH_PROVIDER = "search_provider"
    AI_ANALYSIS = "ai_analysis"


AI_INFERRED = "ai_inferred"
