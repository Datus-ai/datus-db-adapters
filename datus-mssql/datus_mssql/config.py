from pydantic import BaseModel, ConfigDict, Field


class MSSQLConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    host: str = Field(min_length=1, pattern=r"^[^;,{}\\\x00]+$")
    port: int = Field(default=1433, ge=1, le=65535)
    username: str = Field(min_length=1)
    password: str = Field(min_length=1, repr=False, json_schema_extra={"input_type": "password"})
    database: str = Field(default="master", min_length=1)
    schema_name: str = Field(default="dbo", alias="schema", min_length=1)
    trust_server_certificate: bool = False
    hostname_in_certificate: str | None = Field(default=None, min_length=1, pattern=r"^[^\s;,{}\\\x00]+$")
    timeout_seconds: int = Field(default=30, gt=0, le=2**31 - 1)
    query_timeout_seconds: int | None = Field(default=None, gt=0, le=2**31 - 1)
