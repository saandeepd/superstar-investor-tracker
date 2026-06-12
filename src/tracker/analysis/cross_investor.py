"""Cross-investor analytics for the Superstar Investor Tracker.

This module provides analytics that span multiple investors, enabling
consensus detection, portfolio overlap measurement, backtesting of consensus
vs. single-investor picks, quarterly position-change classification, and
DB-backed investor scorecards.

Requirements covered: 14.3, 14.4, 15.4, 15.5, 15.6, 16.1-16.5.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from sqlalchemy import Engine, func
from sqlalchemy.orm import Session

from tracker.analysis.returns import InvestorScorecard, PositionReturn
from tracker.store.tables import HoldingsTimeseries, Position


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass
class ConsensusPick:
    """A stock held by multiple investors (Requirement 15.4)."""

    stock_id: str
    ticker: str | None
    yahoo_symbol: str | None
    conviction_count: int
    investors: list[str] = field(default_factory=list)
    avg_return_pct: float | None = None


@dataclass
class OverlapResult:
    """Portfolio overlap between two investors (Requirement 15.5)."""

    investor_a: str
    investor_b: str
    intersection: list[str]
    intersection_count: int
    union_count: int
    jaccard: float


@dataclass
class ConsensusBacktestResult:
    """Backtest comparing consensus vs. single-investor picks (Requirement 15.6)."""

    consensus_count: int
    consensus_avg_return_pct: float | None
    single_count: int
    single_avg_return_pct: float | None
    consensus_outperformed: bool
    difference_pct: float


@dataclass
class PositionChange:
    """A classified quarterly change in an investor's holding (Requirements 16.1-16.5)."""

    stock_id: str
    ticker: str | None
    from_quarter: str
    to_quarter: str
    from_pct: float
    to_pct: float
    change_type: str  # "NEW", "ADD", "TRIM", "EXIT"


# ---------------------------------------------------------------------------
# Analytics functions
# ---------------------------------------------------------------------------


def consensus_picks(engine: Engine) -> list[ConsensusPick]:
    """Find stocks held by multiple investors, ranked by conviction count.

    For each distinct stock_id in POSITIONS, counts how many distinct investors
    hold it (across all categories). Returns results sorted by conviction_count
    descending.
    """
    with Session(engine) as session:
        positions = session.query(Position).all()

    # Group by stock_id
    stock_map: dict[str, dict] = {}
    for pos in positions:
        if pos.stock_id not in stock_map:
            stock_map[pos.stock_id] = {
                "ticker": pos.ticker,
                "yahoo_symbol": pos.yahoo_symbol,
                "investors": set(),
                "returns": [],
            }
        stock_map[pos.stock_id]["investors"].add(pos.investor)
        if pos.evaluable and pos.total_return_pct is not None:
            stock_map[pos.stock_id]["returns"].append(pos.total_return_pct)

    results: list[ConsensusPick] = []
    for stock_id, info in stock_map.items():
        investors = sorted(info["investors"])
        returns = info["returns"]
        avg_return = statistics.fmean(returns) if returns else None
        results.append(
            ConsensusPick(
                stock_id=stock_id,
                ticker=info["ticker"],
                yahoo_symbol=info["yahoo_symbol"],
                conviction_count=len(investors),
                investors=investors,
                avg_return_pct=avg_return,
            )
        )

    results.sort(key=lambda p: -p.conviction_count)
    return results


def portfolio_overlap(
    engine: Engine, investor_a: str, investor_b: str
) -> OverlapResult:
    """Compute portfolio overlap (Jaccard similarity) between two investors.

    Gets each investor's held stock_ids from POSITIONS and computes the
    intersection, union, and Jaccard index.
    """
    with Session(engine) as session:
        stocks_a = {
            row[0]
            for row in session.query(Position.stock_id)
            .filter(Position.investor == investor_a)
            .all()
        }
        stocks_b = {
            row[0]
            for row in session.query(Position.stock_id)
            .filter(Position.investor == investor_b)
            .all()
        }

    intersection = stocks_a & stocks_b
    union = stocks_a | stocks_b
    jaccard = len(intersection) / len(union) if union else 0.0

    return OverlapResult(
        investor_a=investor_a,
        investor_b=investor_b,
        intersection=sorted(intersection),
        intersection_count=len(intersection),
        union_count=len(union),
        jaccard=jaccard,
    )


def consensus_backtest(engine: Engine) -> ConsensusBacktestResult:
    """Backtest consensus vs. single-investor picks (Requirement 15.6).

    From evaluable POSITIONS, splits into consensus picks (conviction_count >= 2)
    and single-investor picks (conviction_count == 1). Computes mean
    total_return_pct for each group.
    """
    with Session(engine) as session:
        evaluable = (
            session.query(Position)
            .filter(Position.evaluable == True, Position.total_return_pct.isnot(None))  # noqa: E712
            .all()
        )

    consensus_returns: list[float] = []
    single_returns: list[float] = []

    for pos in evaluable:
        if pos.conviction_count >= 2:
            consensus_returns.append(pos.total_return_pct)
        elif pos.conviction_count == 1:
            single_returns.append(pos.total_return_pct)

    consensus_avg = statistics.fmean(consensus_returns) if consensus_returns else None
    single_avg = statistics.fmean(single_returns) if single_returns else None

    # Determine outperformance
    if consensus_avg is not None and single_avg is not None:
        outperformed = consensus_avg > single_avg
        difference = consensus_avg - single_avg
    else:
        outperformed = False
        difference = 0.0

    return ConsensusBacktestResult(
        consensus_count=len(consensus_returns),
        consensus_avg_return_pct=consensus_avg,
        single_count=len(single_returns),
        single_avg_return_pct=single_avg,
        consensus_outperformed=outperformed,
        difference_pct=difference,
    )


def quarterly_changes(engine: Engine, investor: str) -> list[PositionChange]:
    """Classify quarterly position changes for an investor (Requirements 16.1-16.5).

    For each stock, compares consecutive quarters (ordered chronologically) and
    classifies changes as NEW, ADD, TRIM, or EXIT. Returns all changes across
    all stocks, ordered newest-first (by to_quarter descending).
    """
    with Session(engine) as session:
        rows = (
            session.query(HoldingsTimeseries)
            .filter(HoldingsTimeseries.investor == investor)
            .order_by(HoldingsTimeseries.stock_id, HoldingsTimeseries.quarter)
            .all()
        )

    # Group by stock_id
    stock_series: dict[str, list[HoldingsTimeseries]] = {}
    for row in rows:
        stock_series.setdefault(row.stock_id, []).append(row)

    changes: list[PositionChange] = []
    for stock_id, series in stock_series.items():
        # series is already sorted by quarter (from the query)
        for i in range(1, len(series)):
            prev = series[i - 1]
            curr = series[i]
            from_pct = prev.holding_pct
            to_pct = curr.holding_pct

            # Classify the change
            if from_pct == 0 and to_pct > 0:
                change_type = "NEW"
            elif from_pct > 0 and to_pct == 0:
                change_type = "EXIT"
            elif to_pct > from_pct:
                change_type = "ADD"
            elif to_pct < from_pct:
                change_type = "TRIM"
            else:
                # No change (same pct); skip
                continue

            changes.append(
                PositionChange(
                    stock_id=stock_id,
                    ticker=curr.ticker,
                    from_quarter=prev.quarter,
                    to_quarter=curr.quarter,
                    from_pct=from_pct,
                    to_pct=to_pct,
                    change_type=change_type,
                )
            )

    # Sort newest-first by to_quarter descending
    changes.sort(key=lambda c: c.to_quarter, reverse=True)
    return changes


def investor_scorecard_from_db(
    engine: Engine, investor: str
) -> InvestorScorecard | None:
    """Build an InvestorScorecard from DB positions (Requirements 14.3, 14.4).

    Reads POSITIONS for the given investor and computes win rate, average/median
    return, average CAGR, and best/worst position over evaluable entries.
    Returns None if no positions exist for this investor.
    """
    with Session(engine) as session:
        positions = (
            session.query(Position)
            .filter(Position.investor == investor)
            .all()
        )

    if not positions:
        return None

    total_positions = len(positions)

    # Find the category (use the first position's category)
    category = positions[0].category

    # Split evaluable vs excluded
    evaluable: list[Position] = [
        p for p in positions if p.evaluable and p.total_return_pct is not None
    ]
    evaluable_positions = len(evaluable)
    excluded_positions = total_positions - evaluable_positions

    if evaluable_positions == 0:
        return InvestorScorecard(
            investor=investor,
            category=category,
            total_positions=total_positions,
            evaluable_positions=0,
            excluded_positions=excluded_positions,
            win_count=0,
            win_rate_pct=None,
            avg_return_pct=None,
            median_return_pct=None,
            avg_cagr_pct=None,
            best_position=None,
            worst_position=None,
        )

    returns = [p.total_return_pct for p in evaluable]
    cagrs = [p.cagr_pct for p in evaluable if p.cagr_pct is not None]
    win_count = sum(1 for r in returns if r > 0)

    # Build PositionReturn objects for best/worst
    def _to_position_return(p: Position) -> PositionReturn:
        from datetime import date as _date

        return PositionReturn(
            stock_name=p.stock_id,
            ticker=p.ticker,
            status=p.status or "UNKNOWN",
            entry_quarter_key=p.entry_quarter or "",
            entry_date=_date(2000, 1, 1),  # placeholder; not needed for scorecard
            entry_price=p.entry_price or 0.0,
            exit_price=p.exit_price or 0.0,
            total_return_pct=p.total_return_pct or 0.0,
            cagr_pct=p.cagr_pct or 0.0,
            holding_days=p.holding_days or 0,
            latest_holding_pct=p.latest_holding_pct,
        )

    best_pos = max(evaluable, key=lambda p: p.total_return_pct)
    worst_pos = min(evaluable, key=lambda p: p.total_return_pct)

    return InvestorScorecard(
        investor=investor,
        category=category,
        total_positions=total_positions,
        evaluable_positions=evaluable_positions,
        excluded_positions=excluded_positions,
        win_count=win_count,
        win_rate_pct=100.0 * win_count / evaluable_positions,
        avg_return_pct=statistics.fmean(returns),
        median_return_pct=statistics.median(returns),
        avg_cagr_pct=statistics.fmean(cagrs) if cagrs else None,
        best_position=_to_position_return(best_pos),
        worst_position=_to_position_return(worst_pos),
    )


__all__ = [
    "ConsensusPick",
    "OverlapResult",
    "ConsensusBacktestResult",
    "PositionChange",
    "consensus_picks",
    "portfolio_overlap",
    "consensus_backtest",
    "quarterly_changes",
    "investor_scorecard_from_db",
]
