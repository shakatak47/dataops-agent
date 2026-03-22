from __future__ import annotations

import json
from pathlib import Path

from langchain_core.tools import tool
from loguru import logger
from pydantic import BaseModel

from dataops_agent.config import settings


class DownstreamModel(BaseModel):
    name: str
    node_id: str
    materialized: str | None
    tags: list[str]
    is_mart: bool


class ImpactResult(BaseModel):
    failed_model: str
    downstream_models: list[DownstreamModel]
    affected_exposures: list[dict]
    total_downstream: int
    mart_count: int
    exposure_count: int
    impact_tier: str   # LOW | MEDIUM | HIGH
    error: str | None = None


def _load_manifest() -> dict:
    p = Path(settings.dbt_project_dir) / "target" / "manifest.json"
    if not p.exists():
        raise FileNotFoundError(f"manifest.json not found at {p} — run 'dbt compile' first")
    return json.loads(p.read_text())


def _downstream_ids(node_id: str, child_map: dict) -> set[str]:
    direct = set(child_map.get(node_id, []))
    all_ids = set(direct)
    for child in direct:
        all_ids |= _downstream_ids(child, child_map)
    return all_ids


def _tier(mart_count: int, exposure_count: int, total: int) -> str:
    if exposure_count > 0 or mart_count >= 2:
        return "HIGH"
    if mart_count == 1 or total >= 5:
        return "MEDIUM"
    return "LOW"


@tool
def get_downstream_impact(model_name: str) -> dict:
    """
    Analyse downstream impact of a failing dbt model using manifest.json.
    Returns all dependent models and BI exposures affected.

    Args:
        model_name: The name of the failing dbt model (e.g. 'stg_orders').
    """
    logger.info(f"[impact] get_downstream_impact  model={model_name}")
    try:
        manifest = _load_manifest()
        nodes     = manifest.get("nodes", {})
        exposures = manifest.get("exposures", {})
        child_map = manifest.get("child_map", {})

        target_id = next(
            (nid for nid, n in nodes.items()
             if n.get("name") == model_name and nid.startswith("model.")),
            None,
        )
        if not target_id:
            return ImpactResult(
                failed_model=model_name, downstream_models=[], affected_exposures=[],
                total_downstream=0, mart_count=0, exposure_count=0, impact_tier="UNKNOWN",
                error=f"'{model_name}' not found in manifest",
            ).model_dump()

        downstream_ids = _downstream_ids(target_id, child_map)
        model_ids = [i for i in downstream_ids if i.startswith("model.")]

        downstream = []
        mart_count = 0
        for nid in model_ids:
            if nid not in nodes:
                continue
            n = nodes[nid]
            is_mart = "marts" in n.get("path", "") or n.get("name", "").startswith(("mart_", "fct_", "dim_"))
            if is_mart:
                mart_count += 1
            downstream.append(DownstreamModel(
                name=n.get("name", nid),
                node_id=nid,
                materialized=n.get("config", {}).get("materialized"),
                tags=n.get("tags", []),
                is_mart=is_mart,
            ))

        affected_exp = []
        all_involved = {target_id} | set(model_ids)
        for exp_id, exp in exposures.items():
            deps = set(exp.get("depends_on", {}).get("nodes", []))
            if deps & all_involved:
                affected_exp.append({"name": exp.get("name"), "type": exp.get("type")})

        tier = _tier(mart_count, len(affected_exp), len(downstream))
        logger.info(f"[impact] {model_name}: downstream={len(downstream)}  exposures={len(affected_exp)}  tier={tier}")

        return ImpactResult(
            failed_model=model_name,
            downstream_models=downstream,
            affected_exposures=affected_exp,
            total_downstream=len(downstream),
            mart_count=mart_count,
            exposure_count=len(affected_exp),
            impact_tier=tier,
        ).model_dump()

    except FileNotFoundError as e:
        logger.warning(f"[impact] {e}")
        return ImpactResult(
            failed_model=model_name, downstream_models=[], affected_exposures=[],
            total_downstream=0, mart_count=0, exposure_count=0,
            impact_tier="UNKNOWN", error=str(e),
        ).model_dump()
    except Exception as e:
        logger.error(f"[impact] {e}")
        return ImpactResult(
            failed_model=model_name, downstream_models=[], affected_exposures=[],
            total_downstream=0, mart_count=0, exposure_count=0,
            impact_tier="UNKNOWN", error=str(e),
        ).model_dump()
