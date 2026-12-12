"""Shapes of the tool answers (pydantic models)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# PYDANTIC MODELS
# ---------------------------------------------------------------------------


class AreaStatus(BaseModel):
    area: str
    status: Literal["GREEN", "YELLOW", "RED"]
    anomalies: list[str] = Field(default_factory=list)


class AreaBreakdown(BaseModel):
    serial_number: str
    model: str
    overall_status: Literal["GREEN", "YELLOW", "RED"]
    areas: list[AreaStatus]


class ParameterConformity(BaseModel):
    area: str
    parameter: str
    value: float  # mean of the readings
    readings: int  # the stored reading and its repeat readings
    traffic_light: Literal["GREEN", "YELLOW", "RED"]  # of the value
    uncertainty: float  # standard uncertainty of the value
    probability_green: float  # of the true value
    probability_yellow: float
    probability_red: float
    verdict: Literal["GREEN", "YELLOW", "RED", "UNCERTAIN"]
    # what the promotion does: pass, measure again, ask the person, or block
    promotion: Literal["pass", "measure", "person", "block"]


class ConformityCheck(BaseModel):
    serial_number: str
    confidence_level: float
    confirmed_green: int  # parameters that pass; every other one is listed
    needs_attention: list[ParameterConformity]
    advice: str


class SimilarCase(BaseModel):
    serial_number: str
    model: str
    similarity_score: float
    primary_area: str
    actions_taken: list[str]
    resolved_date: str


class VehicleComparison(BaseModel):
    serial_a: str
    serial_b: str
    differences: dict[str, dict]


class FleetAnomaly(BaseModel):
    serial_number: str
    model: str
    inspection_date: str
    red_parameters: int
    yellow_parameters: int
    red_areas: int
    yellow_areas: int
    worst_area: str | None  # None when every area is GREEN


class FleetStats(BaseModel):
    total_vehicles: int
    in_diagnostic: int
    manufactured: int
    pass_rate_pct: float
    avg_days_to_pass: float
    most_common_fail_area: str


class FailAreaHeatmap(BaseModel):
    powertrain_failures: int
    electrical_failures: int
    chassis_failures: int
    adas_failures: int
    total_history_entries: int


class SalesSummary(BaseModel):
    total_sold: int
    total_unsold: int
    total_revenue_eur: float
    avg_price_eur: float


class RevenueByModel(BaseModel):
    model: str
    units_sold: int
    total_revenue_eur: float
    avg_price_eur: float


class TopCustomer(BaseModel):
    customer_name: str
    customer_id: str
    purchases: int
    total_spent_eur: float


class VehicleStatusSummary(BaseModel):
    serial_number: str
    model: str
    status: Literal["PASS", "FAIL"]
    inspection_date: str
    technician: str


class SaleRecord(BaseModel):
    serial_number: str
    sold: bool
    sale_date: str
    customer_name: str
    customer_id: str
    sale_price_eur: float
    dealer: str
    warranty_years: int


class UnsoldVehicle(BaseModel):
    serial_number: str
    model: str
    pass_date: str
    days_since_pass: int


class PromotionResult(BaseModel):
    success: bool = Field(description="True if the vehicle was promoted to PASS")
    previous_status: str = Field(description="Previous status of the vehicle")
    current_status: str = Field(description="New status of the vehicle")
    message: str = Field(description="Technical details of the operation")


class InterventionResult(BaseModel):
    serial_number: str
    primary_area: str
    area_status: str
    outcome: str
    actions_taken: list[str]
    date: str
    message: str


class Change(BaseModel):
    time: str = Field(description="When it was saved, with the time zone")
    tool: str
    serial_number: str | None
    before: dict | None = Field(description="Values replaced; None if only added")
    after: dict
    confirmed_by_person: bool = Field(
        description="True if the person confirmed it in a form; False if no form was needed"
    )
    program: str | None = Field(
        description="Program that asked, as it declares itself; not the person"
    )


class NoteResult(BaseModel):
    title: str
    associated_serial: str | None
    message: str
