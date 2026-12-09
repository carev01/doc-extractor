"""Pydantic schemas for Vendor."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class VendorCreate(BaseModel):
    name: str
    website: str | None = None


class VendorUpdate(BaseModel):
    name: str | None = None
    website: str | None = None


class VendorResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    website: str | None
    tier_id: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime


class VendorListItem(VendorResponse):
    """A vendor plus the content summary the Vendors page shows on each row."""
    product_count: int = 0
    source_count: int = 0
    # Most recent extraction across the vendor's sources; None if never run.
    last_extracted_at: datetime | None = None


class VendorListResponse(BaseModel):
    vendors: list[VendorListItem]
    total: int
