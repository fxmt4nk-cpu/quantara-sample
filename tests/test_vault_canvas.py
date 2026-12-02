"""Unit tests for JSON Canvas 1.0 pipeline visualization."""

from __future__ import annotations

import json

from quantara.reporting.vault.canvas import generate_pipeline_canvas


def test_generate_pipeline_canvas_valid_json() -> None:
    """Test generated canvas parses as valid JSON Canvas 1.0."""
    raw = generate_pipeline_canvas(soak_count=39, live_count=0)
    data = json.loads(raw)

    assert "nodes" in data
    assert "edges" in data
    assert isinstance(data["nodes"], list)
    assert isinstance(data["edges"], list)
    assert len(data["nodes"]) == 4
    assert len(data["edges"]) == 3

    node_ids = {n["id"] for n in data["nodes"]}
    assert node_ids == {"node_factory", "node_soak", "node_gate", "node_live"}

    # Validate node structures
    valid_sides = {"top", "right", "bottom", "left"}
    for n in data["nodes"]:
        assert n["type"] == "text"
        assert isinstance(n["x"], int)
        assert isinstance(n["y"], int)
        assert isinstance(n["width"], int)
        assert isinstance(n["height"], int)
        assert isinstance(n["text"], str)

    # Validate edge structures
    for e in data["edges"]:
        assert e["fromNode"] in node_ids
        assert e["toNode"] in node_ids
        assert e["fromSide"] in valid_sides
        assert e["toSide"] in valid_sides
        assert e["toEnd"] == "arrow"
        assert isinstance(e.get("label"), str)


def test_pipeline_canvas_content_and_interpolation() -> None:
    """Test canvas contains required institutional gates and counts."""
    raw = generate_pipeline_canvas(soak_count=41, live_count=2)
    data = json.loads(raw)

    node_map = {n["id"]: n for n in data["nodes"]}

    # Check Soak Fleet node
    soak_text = node_map["node_soak"]["text"]
    assert "41 Strategies" in soak_text

    # Check Live Allocation node
    live_text = node_map["node_live"]["text"]
    assert "2 Live Strategies" in live_text
    assert "Jay (Founder & CIO)" in live_text

    # Check Option B Gate node
    gate_text = node_map["node_gate"]["text"]
    assert "Option B Graduation Gate" in gate_text
    assert "N \\ge 20" in gate_text or "N >= 20" in gate_text or "20" in gate_text
    assert "Sharpe" in gate_text
    assert "Kelly" in gate_text
    assert "SQN" in gate_text
    assert "Drawdown" in gate_text
