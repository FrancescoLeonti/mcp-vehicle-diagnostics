"""MCP tools on sales: summary, revenue, customers, sale registration, unsold stock."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Annotated, Any

from fastmcp import Context, FastMCP
from fastmcp.dependencies import CurrentContext
from pydantic import Field

from vehicle_diagnostics import storage
from vehicle_diagnostics.change_log import record_change
from vehicle_diagnostics.errors import (
    DiagnosticsError,
    VehicleNotFoundError,
    _handle_domain_errors,
)
from vehicle_diagnostics.labels import READS, REPLACES
from vehicle_diagnostics.models import (
    RevenueByModel,
    SaleRecord,
    SalesSummary,
    TopCustomer,
    UnsoldVehicle,
)
from vehicle_diagnostics.resources import tell_changed
from vehicle_diagnostics.storage import _file_io_lock, _find_vehicle, save_json

# Checked when a tool is called, before it runs; the limits reach the model
# through the tool's input schema. Text in place of a number is refused.
MAX_PRICE_EUR = 1_000_000  # above this, most likely a typing error
MAX_WARRANTY_YEARS = 10
Price = Annotated[
    float, Field(strict=True, gt=0, le=MAX_PRICE_EUR, allow_inf_nan=False)
]
WarrantyYears = Annotated[int, Field(strict=True, ge=0, le=MAX_WARRANTY_YEARS)]
Name = Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]
TopK = Annotated[int, Field(strict=True, ge=1)]
Days = Annotated[int, Field(strict=True, ge=0)]


def register(mcp: FastMCP) -> None:
    @mcp.tool(annotations=READS)
    async def sales_summary(ctx: Context = CurrentContext()) -> SalesSummary:
        """
        Sales Summary: How many vehicles were sold, how many are
        still available, total revenue, and average price per vehicle.

        Examples of natural queries:
        - “How many sales did we make?”
        - “What is the total revenue?”
        - “Tell me the sales status”
        """
        sold, unsold, rev = 0, 0, 0.0
        for folder in storage.PROD_DIR.iterdir():
            if not folder.is_dir():
                continue
            s = folder / "sales_record.json"
            if s.exists():
                rec = json.loads(s.read_text(encoding="utf-8"))
                if rec.get("sold"):
                    sold += 1
                    rev += rec.get("sale_price_eur", 0) or 0
                else:
                    unsold += 1
        avg = round(rev / sold, 2) if sold else 0.0
        await ctx.info(f"Sales: sold={sold}, rev={rev:.0f}€")
        return SalesSummary(
            total_sold=sold,
            total_unsold=unsold,
            total_revenue_eur=rev,
            avg_price_eur=avg,
        )

    @mcp.tool(annotations=READS)
    async def revenue_by_model(ctx: Context = CurrentContext()) -> list[RevenueByModel]:
        """
        Breakdown of revenue by vehicle model, sorted by descending revenue.
        """
        model_data: dict[str, dict] = {}
        for folder in storage.PROD_DIR.iterdir():
            if not folder.is_dir():
                continue
            r = folder / "diagnostic_report.json"
            s = folder / "sales_record.json"
            if not (r.exists() and s.exists()):
                continue
            model = json.loads(r.read_text(encoding="utf-8"))["model"]
            sale = json.loads(s.read_text(encoding="utf-8"))
            if model not in model_data:
                model_data[model] = {"units": 0, "revenue": 0.0}
            if sale.get("sold"):
                model_data[model]["units"] += 1
                model_data[model]["revenue"] += sale.get("sale_price_eur", 0) or 0

        result = sorted(
            [
                RevenueByModel(
                    model=m,
                    units_sold=v["units"],
                    total_revenue_eur=v["revenue"],
                    avg_price_eur=round(v["revenue"] / v["units"], 2)
                    if v["units"]
                    else 0.0,
                )
                for m, v in model_data.items()
            ],
            key=lambda x: x.total_revenue_eur,
            reverse=True,
        )
        await ctx.info(f"Revenue by model: {len(result)} models")
        return result

    @mcp.tool(annotations=READS)
    async def top_customers(
        top_k: TopK = 5,
        ctx: Context = CurrentContext(),
    ) -> list[TopCustomer]:
        """
        Sort customers by number of purchases and total spending.

        Args:
            top_k: Number of customers to return, at least 1 (default 5).
        """
        cust: dict[str, dict] = {}
        for folder in storage.PROD_DIR.iterdir():
            if not folder.is_dir():
                continue
            s = folder / "sales_record.json"
            if not s.exists():
                continue
            rec = json.loads(s.read_text(encoding="utf-8"))
            if not rec.get("sold"):
                continue
            cid = rec.get("customer_id", "UNKNOWN")
            if cid not in cust:
                cust[cid] = {"name": rec.get("customer_name", "?"), "n": 0, "tot": 0.0}
            cust[cid]["n"] += 1
            cust[cid]["tot"] += rec.get("sale_price_eur", 0) or 0

        result = sorted(
            [
                TopCustomer(
                    customer_name=v["name"],
                    customer_id=cid,
                    purchases=v["n"],
                    total_spent_eur=v["tot"],
                )
                for cid, v in cust.items()
            ],
            key=lambda x: (-x.purchases, -x.total_spent_eur),
        )
        await ctx.info(f"Top customers: {len(result)}")
        return result[:top_k]

    @mcp.tool(annotations=REPLACES)
    @_handle_domain_errors
    async def register_sale(
        serial_number: str,
        customer_name: Name,
        customer_id: Name,
        sale_price_eur: Price,
        dealer: Name,
        warranty_years: WarrantyYears = 3,
        ctx: Context = CurrentContext(),
    ) -> SaleRecord:
        """
        Register the sale of a vehicle that has passed diagnostics.
        Updates the sales_record.json file in Manufactured Vehicles and
        notifies the manufactured resource. Only works on PASS vehicles
        that have not yet been sold.

        Examples of natural language requests:
        - "Register the sale of vehicle ABC123DE to Mario Rossi for 18500 euros"
        - "Vehicle XYZ789AB was sold to customer CUST-042 at dealer Ferus Rome North"
        - "Mark vehicle ABC123DE as sold"

        Args:
            serial_number: Serial number of the vehicle to sell.
            customer_name: Full name of the buyer, 1–100 characters.
            customer_id: Customer ID (e.g., 'CUST-042'), 1–100 characters.
            sale_price_eur: Sale price in euros: a number above 0 and at most
                1,000,000.
            dealer: Name of the dealership handling the sale, 1–100 characters.
            warranty_years: Warranty duration in whole years, 0–10 (default 3).
        """
        # Read and write under one lock: a vehicle can never be sold twice.
        async with _file_io_lock:
            folder, data = _find_vehicle(serial_number)
            if folder is None or not data:
                raise VehicleNotFoundError(serial_number)
            if data["status"] != "PASS":
                raise DiagnosticsError(
                    f"Vehicle {serial_number} has status {data['status']}. "
                    "Only PASS vehicles can be sold. "
                    "Use confirm_repair_and_promote to promote the vehicle first."
                )

            sales_path = folder / "sales_record.json"
            if sales_path.exists():
                existing = json.loads(sales_path.read_text(encoding="utf-8"))
                if existing.get("sold"):
                    raise DiagnosticsError(
                        f"Vehicle {serial_number} has already been sold "
                        f"to {existing['customer_name']} on {existing['sale_date']}."
                    )

            today = datetime.now().date().isoformat()
            record: dict[str, Any] = {
                "serial_number": serial_number,
                "sold": True,
                "sale_date": today,
                "customer_name": customer_name,
                "customer_id": customer_id,
                "sale_price_eur": sale_price_eur,
                "dealer": dealer,
                "warranty_years": warranty_years,
            }
            save_json(sales_path, record)
            # The customer's name stays only in the sale.
            record_change(
                ctx,
                "register_sale",
                serial_number,
                before={"sold": False},
                after={
                    "sold": True,
                    "customer_id": customer_id,
                    "sale_price_eur": sale_price_eur,
                    "dealer": dealer,
                },
            )

        await ctx.info(
            f"Sale registered: {serial_number} → {customer_name} "
            f"| €{sale_price_eur} | {dealer}"
        )
        await tell_changed(ctx, "diagnostics://vehicles/manufactured")

        return SaleRecord(**record)

    @mcp.tool(annotations=READS)
    async def unsold_vehicles(
        days_threshold: Days = 30,
        ctx: Context = CurrentContext(),
    ) -> list[UnsoldVehicle]:
        """
        List PASS vehicles that have not been sold within the given number
        of days since their promotion to PASS (pass_date), when they became
        ready to sell. Useful for identifying stagnant stock that may require
        a commercial push or price revision.

        Examples of natural language requests:
        - "Which vehicles have been sitting unsold for more than 30 days?"
        - "Show me the stagnant stock"
        - "Are there vehicles that passed diagnostics but haven't been sold yet?"

        Args:
            days_threshold: Minimum days since the promotion to flag a vehicle,
                0 or more (default 30).
        """
        from datetime import date

        result = []
        today = date.today()

        for folder in storage.PROD_DIR.iterdir():
            if not folder.is_dir():
                continue
            r = folder / "diagnostic_report.json"
            s = folder / "sales_record.json"
            if not (r.exists() and s.exists()):
                continue

            rec = json.loads(s.read_text(encoding="utf-8"))
            data = json.loads(r.read_text(encoding="utf-8"))

            if rec.get("sold"):
                continue

            try:
                passed = date.fromisoformat(data["pass_date"])
                days_elapsed = (today - passed).days
            except (KeyError, TypeError, ValueError):
                continue  # no valid promotion date: cannot say how long it waited

            if days_elapsed >= days_threshold:
                result.append(
                    UnsoldVehicle(
                        serial_number=data["serial_number"],
                        model=data["model"],
                        pass_date=data["pass_date"],
                        days_since_pass=days_elapsed,
                    )
                )

        result.sort(key=lambda x: x.days_since_pass, reverse=True)

        await ctx.info(
            f"Unsold vehicles older than {days_threshold} days: {len(result)}"
        )
        return result
