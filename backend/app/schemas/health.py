"""Response schemas for application metadata and health checks."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class RootResponse(BaseModel):
    """Metadata returned by the API root endpoint."""

    name: str = Field(description="Application display name.")
    version: str = Field(description="Application version.")
    environment: str = Field(description="Active application environment.")
    docs_url: str = Field(description="Interactive API documentation URL.")
    health_url: str = Field(description="Health check URL.")


class HealthResponse(BaseModel):
    """Consistent health response returned by the health endpoint."""

    status: Literal["ok"] = Field(
        default="ok",
        description="Current service health status.",
    )
    service: str = Field(description="Application display name.")
    version: str = Field(description="Application version.")
    environment: str = Field(description="Active application environment.")


class ReadinessResponse(BaseModel):
    """Readiness response indicating whether the database is available."""

    status: Literal["ready", "unavailable"] = Field(
        description="Current database readiness status.",
    )
    service: str = Field(description="Application display name.")
    version: str = Field(description="Application version.")
    environment: str = Field(description="Active application environment.")
