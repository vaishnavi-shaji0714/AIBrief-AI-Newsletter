from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, HttpUrl


class Story(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = Field(min_length=3, max_length=60, pattern=r"^[a-z0-9-]+$")
    headline: str = Field(min_length=20, max_length=90)
    body: str = Field(min_length=350, max_length=900)
    why: str = Field(min_length=120, max_length=320)
    take: str = Field(min_length=80, max_length=240)
    source_url: HttpUrl
    source_title: str = Field(min_length=3, max_length=140)


class Issue(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        populate_by_name=True,
    )

    issue_date: date
    subject: str = Field(min_length=20, max_length=80)
    preheader: str = Field(min_length=10, max_length=120)
    intro: str = Field(min_length=120, max_length=500)
    stories: list[Story] = Field(min_length=3, max_length=4)
    generated_at: datetime
    # Stored in JSON as "model" so the contract stays readable.
    model_name: str = Field(alias="model", min_length=2, max_length=120)

    def as_contract_dict(self) -> dict:
        return self.model_dump(mode="json", by_alias=True)
