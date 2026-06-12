"""Publication-cadence configuration.

``CadenceConfig`` captures how long after a reporting period ends each source
publishes its data: superstar holdings publish quarterly plus a lag, mutual
fund holdings monthly plus a lag, and bulk/block deals end-of-day (no lag
offset needed). These offsets drive the Collection_Scheduler's "is the stored
data current?" decision.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class CadenceConfig:
    """Publication-lag offsets used by the Collection_Scheduler (Requirement 4).

    Offsets are expressed as the publication lag in days after the period end:
    superstar holdings become available ``superstar_holdings_lag_days`` days
    after quarter end, and mutual fund holdings ``mutual_fund_lag_days`` days
    after month end. Bulk/block deals are end-of-day and need no lag offset.
    """

    superstar_holdings_lag_days: int = 11  # quarterly + 11 days
    mutual_fund_lag_days: int = 11  # monthly + 11 days
