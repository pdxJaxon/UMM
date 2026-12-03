"""CLI entry point for deterministic historical draft backtests."""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterable
from typing import Any

from app.services.historical_backtest import (
    FileDraftPicksProvider,
    FileProspectSource,
    HistoricalDraftDataset,
    NflverseHistoricalDatasetProvider,
    build_deterministic_replay,
    build_source_rank_baseline_replay,
    run_historical_backtest,
)


def run_pilot(
    seasons: Iterable[int],
    dataset_provider: Any | None = None,
    draft_picks_file: str | None = None,
    combine_file: str | None = None,
    players_file: str | None = None,
) -> dict[str, object]:
    """Load seasons, compare baseline and configured replay, and return coverage context."""
    years = [int(season) for season in seasons]
    if dataset_provider is not None:
        provider = dataset_provider
    else:
        if bool(combine_file) != bool(players_file):
            raise ValueError("--combine-file and --players-file must be provided together")
        provider = NflverseHistoricalDatasetProvider(
            draft_picks_source=FileDraftPicksProvider(draft_picks_file) if draft_picks_file else None,
            prospect_source=FileProspectSource(combine_file, players_file) if combine_file else None,
        )
    datasets: list[HistoricalDraftDataset] = provider.load(years)

    configured_replays = {}
    baseline_replays = {}

    def configured_predictor(year: int, team_id: str, dataset: HistoricalDraftDataset):
        if id(dataset) not in configured_replays:
            configured_replays[id(dataset)] = build_deterministic_replay(dataset)
        return configured_replays[id(dataset)].get(team_id, ())

    def baseline_predictor(year: int, team_id: str, dataset: HistoricalDraftDataset):
        if id(dataset) not in baseline_replays:
            baseline_replays[id(dataset)] = build_source_rank_baseline_replay(dataset)
        return baseline_replays[id(dataset)].get(team_id, ())

    baseline_result = run_historical_backtest(datasets, baseline_predictor, allow_unmatched_actuals=True)
    configured_result = run_historical_backtest(datasets, configured_predictor, allow_unmatched_actuals=True)
    coverage = [_coverage(dataset) for dataset in datasets]
    return {
        "seasons": list(configured_result.seasons),
        "aggregate": configured_result.aggregate,
        "team_results": list(configured_result.team_results),
        "coverage": coverage,
        "comparison": _comparison(baseline_result.aggregate, configured_result.aggregate),
        "scenarios": {
            "source_rank_baseline": {
                "aggregate": baseline_result.aggregate,
                "team_results": list(baseline_result.team_results),
            },
            "configured_replay": {
                "aggregate": configured_result.aggregate,
                "team_results": list(configured_result.team_results),
            },
        },
        "limitations": _limitations(coverage),
    }


def main() -> int:
    """Run the pilot and print a JSON report suitable for CI or later tuning."""
    parser = argparse.ArgumentParser(description="Run a deterministic UMockMe historical draft backtest")
    parser.add_argument("--start-season", type=int, required=True)
    parser.add_argument("--end-season", type=int, required=True)
    parser.add_argument("--draft-picks-file", type=str, help="Local parquet draft-pick outcomes file")
    parser.add_argument("--combine-file", type=str, help="Local parquet combine measurements file")
    parser.add_argument("--players-file", type=str, help="Local parquet player identity file")
    args = parser.parse_args()
    if args.end_season < args.start_season:
        parser.error("--end-season must be greater than or equal to --start-season")

    report = run_pilot(
        range(args.start_season, args.end_season + 1),
        draft_picks_file=args.draft_picks_file,
        combine_file=args.combine_file,
        players_file=args.players_file,
    )
    print(json.dumps(report, sort_keys=True))
    return 0


def _coverage(dataset: HistoricalDraftDataset) -> dict[str, object]:
    """Report populated historical inputs without implying missing data is valid."""
    picking_teams = tuple(team_id for team_id, picks in dataset.actual_picks.items() if picks)
    actual_picks = sum(len(picks) for picks in dataset.actual_picks.values())
    unmatched = sum(
        1
        for picks in dataset.actual_picks.values()
        for pick in picks
        if str(pick["player_id"]) not in {str(prospect.get("player_id") or prospect.get("id")) for prospect in dataset.prospects}
    )
    matched = max(actual_picks - unmatched, 0)
    return {
        "draft_year": dataset.draft_year,
        "as_of": dataset.as_of.isoformat(),
        "prospects": len(dataset.prospects),
        "teams_with_actual_picks": len(picking_teams),
        "actual_picks": actual_picks,
        "matched_actual_picks": matched,
        "prospects_missing_from_outcomes": unmatched,
        "identity_match_rate": round((matched / actual_picks * 100), 2) if actual_picks else None,
        "teams_with_needs": sum(bool(dataset.team_needs.get(team_id)) for team_id in picking_teams),
        "teams_with_staff": sum(bool(dataset.team_staff.get(team_id)) for team_id in picking_teams),
        "teams_with_tendencies": sum(bool(dataset.team_tendencies.get(team_id)) for team_id in picking_teams),
    }


def _comparison(baseline: dict[str, object], configured: dict[str, object]) -> dict[str, object]:
    """Summarize configured replay performance relative to source-rank baseline."""
    return {
        "exact_pick_rate_delta": round(float(configured["exact_pick_rate"]) - float(baseline["exact_pick_rate"]), 2),
        "player_hit_rate_delta": round(float(configured["player_hit_rate"]) - float(baseline["player_hit_rate"]), 2),
        "mean_absolute_pick_error_delta": _delta_optional(
            configured.get("mean_absolute_pick_error"), baseline.get("mean_absolute_pick_error")
        ),
    }


def _delta_optional(current: object, baseline: object) -> float | None:
    """Return rounded numeric delta when both values are present."""
    if current is None or baseline is None:
        return None
    return round(float(current) - float(baseline), 2)


def _limitations(coverage: list[dict[str, object]]) -> list[str]:
    """Describe data-coverage caveats so pilot metrics are not overinterpreted."""
    limitations = []
    if any((row.get("identity_match_rate") or 0) < 100 for row in coverage):
        limitations.append(
            "Prospect identity coverage is incomplete for at least one season; treat results as exploratory."
        )
    if any(
        0 < int(row.get("teams_with_needs", 0)) < int(row.get("teams_with_actual_picks", 0))
        for row in coverage
    ):
        limitations.append(
            "At least one season has team-needs input for only some picking teams; configured replay cannot evaluate needs-driven behavior for all teams."
        )
    if any(
        int(row.get("teams_with_actual_picks", 0)) > 0 and int(row.get("teams_with_needs", 0)) == 0
        for row in coverage
    ):
        limitations.append(
            "At least one season has no team-needs input; configured replay cannot evaluate needs-driven behavior there."
        )
    if any(
        0 < int(row.get("teams_with_staff", 0)) < int(row.get("teams_with_actual_picks", 0))
        for row in coverage
    ):
        limitations.append(
            "At least one season has staff history for only some picking teams; management-tendency effects are absent for those teams."
        )
    if any(
        int(row.get("teams_with_actual_picks", 0)) > 0 and int(row.get("teams_with_staff", 0)) == 0
        for row in coverage
    ):
        limitations.append(
            "At least one season has no staff history input; management-tendency effects are absent in those snapshots."
        )
    if any(
        0 < int(row.get("teams_with_tendencies", 0)) < int(row.get("teams_with_actual_picks", 0))
        for row in coverage
    ):
        limitations.append(
            "At least one season has team-tendency input for only some picking teams; configured replay does not reflect tendency adjustments for all teams."
        )
    if any(
        int(row.get("teams_with_actual_picks", 0)) > 0 and int(row.get("teams_with_tendencies", 0)) == 0
        for row in coverage
    ):
        limitations.append(
            "At least one season has no team-tendency input; configured replay does not reflect tendency adjustments."
        )
    return limitations


if __name__ == "__main__":
    raise SystemExit(main())