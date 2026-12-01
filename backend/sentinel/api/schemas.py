from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, EmailStr, Field, model_validator


class AccountCreate(BaseModel):
    email: EmailStr


class AreaCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    geometry: dict[str, Any] | None = Field(default=None, description="GeoJSON Polygon or MultiPolygon")
    center: tuple[float, float] | None = Field(default=None, description="[lon, lat] for a circular area")
    radius_nm: float | None = Field(default=None, gt=0, le=500)

    @model_validator(mode="after")
    def one_shape(self) -> AreaCreate:
        circle = self.center is not None and self.radius_nm is not None
        if bool(self.geometry) == circle:
            raise ValueError("provide either geometry, or center and radius_nm")
        if self.geometry and self.geometry.get("type") not in ("Polygon", "MultiPolygon"):
            raise ValueError("geometry must be a GeoJSON Polygon or MultiPolygon")
        if self.center:
            lon, lat = self.center
            if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                raise ValueError("center out of range")
        return self


class AlertRuleCreate(BaseModel):
    area_id: int
    channel: Literal["webhook", "discord"]
    target: str = Field(max_length=500)
    kinds: list[Literal["jamming", "spoofing"]] = ["jamming", "spoofing"]
    min_severity: Literal["low", "medium", "high"] = "medium"
