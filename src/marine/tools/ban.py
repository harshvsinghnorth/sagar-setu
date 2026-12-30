"""Tool: is fishing banned by law for a boat from this harbour on this day?

A notice beside the verdict, never a part of it. The engine speaks about the sea; this is the law.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from marine.geo.closed_season import CHECKED, Ban, Coast, Where, bans_for, coast_at, national
from marine.ledger import Observation
from marine.tools.context import ToolContext
from marine.tools.windows import IST

ORDER_URL = "https://fsi.gov.in/sites/default/files/ministry-notifications-Document/FishingBan.pdf"

Status = Literal["in_force", "soon", "none"]


class BanQuery(BaseModel):
    on: date  # the day of the trip, or today for "is there a ban?"
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    asked: bool = False  # the question is about the ban: also tell when the next one is


class BanNotice(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    status: Status
    on: date
    asked: bool = False
    state: str | None = None
    coast: Coast | None = None
    bans: list[Ban] = Field(default_factory=list)  # only those worth telling

    @property
    def order_url(self) -> str | None:
        """The Centre's order, if one of the bans told is the one it makes."""
        return ORDER_URL if any(b.where == Where.FAR for b in self.bans) else None

    @property
    def confirmed(self) -> bool:
        return all(b.confirmed for b in self.bans)


def check_fishing_ban(ctx: ToolContext, q: BanQuery) -> BanNotice | None:
    """What to tell about the yearly fishing bans. None: nothing in force or starting soon, and
    nobody asked. The check is in the ledger either way."""
    here = coast_at(q.lat, q.lon) if q.lat is not None and q.lon is not None else None
    state, coast = here or (None, None)
    if here is None and not q.asked:
        ctx.ledger.add_missing("fishing_ban", "this point is not near a known stretch of coast")
        return None
    bans = bans_for(state, coast, q.on) if state and coast else national(q.on)
    now = [b for b in bans if b.in_force(q.on)]
    soon = [b for b in bans if b.soon(q.on)]
    status: Status = "in_force" if now else "soon" if soon else "none"
    told = bans if q.asked else now + soon
    main = (now or soon or bans)[0]
    ctx.ledger.add(
        Observation(
            variable="fishing_ban_in_force",
            value=1.0 if now else 0.0,
            unit="bool",
            source=main.source,
            valid_time=datetime.combine(q.on, time(12), IST),
            fetched_at=datetime.combine(CHECKED, time(12), UTC),  # when the orders were read
            distance_km=0.0,
            confidence=1.0 if main.confirmed else 0.7,
            note=f"{main.start:%d %b %Y} to {main.end:%d %b %Y}"
            + ("" if main.confirmed else "; usual dates, the order for that year was not read"),
            provenance="cache",
        )
    )
    if not told:
        return None
    return BanNotice(status=status, on=q.on, asked=q.asked, state=state, coast=coast, bans=told)
