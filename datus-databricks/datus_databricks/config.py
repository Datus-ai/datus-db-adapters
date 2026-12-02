# Copyright 2025-present DatusAI, Inc.
# Licensed under the Apache License, Version 2.0.
# See http://www.apache.org/licenses/LICENSE-2.0 for details.

from typing import Literal, Optional
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

AuthMode = Literal["oauth_profile", "access_token", "oauth_m2m"]


class DatabricksConfig(BaseModel):
    """Databricks SQL warehouse connection configuration.

    Datus ``catalog`` is a Unity Catalog catalog. Datus ``schema`` is the
    Unity Catalog schema. OAuth tokens are not stored here: ``oauth_profile``
    names a Databricks CLI profile whose token cache lives outside this package.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True, serialize_by_alias=True, hide_input_in_errors=True)

    host: str = Field(..., description="Workspace hostname, without a scheme")
    warehouse_id: Optional[str] = Field(default=None, description="SQL warehouse id")
    http_path: Optional[str] = Field(default=None, description="SQL warehouse HTTP path")
    catalog: Optional[str] = Field(
        default=None, description="Initial catalog; defaults to the warehouse session catalog"
    )
    schema_name: Optional[str] = Field(
        default=None,
        alias="schema",
        description="Initial schema; defaults to the warehouse session schema",
    )
    auth_mode: AuthMode = Field(
        default="oauth_profile",
        description="Use a CLI profile, personal access token, or OAuth service principal",
    )
    profile: Optional[str] = Field(default=None, description="Databricks CLI profile name")
    access_token: Optional[SecretStr] = Field(
        default=None,
        min_length=1,
        description="Databricks personal access token",
        json_schema_extra={"input_type": "password"},
    )
    client_id: Optional[str] = Field(default=None, description="OAuth service principal application ID")
    client_secret: Optional[SecretStr] = Field(
        default=None,
        min_length=1,
        description="OAuth service principal secret",
        json_schema_extra={"input_type": "password"},
    )
    timeout_seconds: int = Field(default=120, gt=0, description="Datus operation timeout in seconds")

    @model_validator(mode="before")
    @classmethod
    def omit_empty_database(cls, value):
        if isinstance(value, dict) and "database" in value:
            if str(value["database"] or "").strip():
                raise ValueError(
                    "Unexpected database field for Databricks; use schema for the namespace below a catalog"
                )
            return {key: item for key, item in value.items() if key != "database"}
        return value

    @field_validator("host")
    @classmethod
    def normalize_host(cls, value: str) -> str:
        text = str(value).strip()
        if "://" in text:
            parsed = urlsplit(text)
            text = parsed.netloc or parsed.path
        text = text.split("/")[0].strip()
        if text.endswith(":443"):
            text = text[: -len(":443")]
        if not text:
            raise ValueError("host must not be empty")
        return text

    @field_validator("catalog", "schema_name", "warehouse_id", "http_path", "profile", "client_id", mode="before")
    @classmethod
    def normalize_optional_strings(cls, value):
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @model_validator(mode="after")
    def validate_target_and_auth(self):
        self._validate_warehouse()
        self._validate_auth()
        return self

    def _validate_warehouse(self) -> None:
        derived = f"/sql/1.0/warehouses/{self.warehouse_id}" if self.warehouse_id else ""
        if self.http_path and not self.http_path.startswith("/"):
            raise ValueError("http_path must start with /")
        if self.http_path and derived and self.http_path != derived:
            raise ValueError("http_path does not match warehouse_id")
        if not self.http_path and not self.warehouse_id:
            raise ValueError("warehouse_id or http_path is required")

    def _validate_auth(self) -> None:
        if self.auth_mode == "oauth_m2m":
            if not self.client_id or not self.client_secret:
                raise ValueError("client_id and client_secret are required for oauth_m2m")
            if self.profile or self.access_token:
                raise ValueError("profile and access_token cannot be used with oauth_m2m")
            return
        if self.client_id or self.client_secret:
            raise ValueError("client_id and client_secret require oauth_m2m")
        if self.auth_mode == "oauth_profile":
            if not self.profile:
                raise ValueError("profile is required when auth_mode is oauth_profile")
            if self.access_token is not None:
                raise ValueError("Configure only one of profile or access_token")
            return
        if self.access_token is None:
            raise ValueError("access_token is required when auth_mode is access_token")
        if self.profile:
            raise ValueError("Configure only one of profile or access_token")

    def resolved_http_path(self) -> str:
        if self.http_path:
            return self.http_path
        return f"/sql/1.0/warehouses/{self.warehouse_id}"
