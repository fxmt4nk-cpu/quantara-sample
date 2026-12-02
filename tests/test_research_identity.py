"""Failing-first tests for experiment / prompt fingerprints (Phase 4 rulings R1, R5)."""

from typing import Any

import pytest

from quantara.research.identity import experiment_fingerprint, prompt_fingerprint

SEED_CONFIG: dict[str, Any] = {"alpha": 0.5, "name": "rsi"}


def _experiment_kwargs() -> dict[str, Any]:
    return {
        "code_revision": "deadbeef",
        "manifest_checksum": "0" * 64,
        "seed": 42,
        "config": SEED_CONFIG,
        "data_version": "2026-10-06",
        "prompt_ref": "prompt#1",
    }


def test_same_inputs_produce_same_fingerprint() -> None:
    first = experiment_fingerprint(**_experiment_kwargs())
    second = experiment_fingerprint(**_experiment_kwargs())

    assert first == second
    assert len(first) == 64


def test_config_key_order_does_not_change_fingerprint() -> None:
    reordered = dict(_experiment_kwargs())
    reordered["config"] = {"name": "rsi", "alpha": 0.5}

    assert experiment_fingerprint(**_experiment_kwargs()) == experiment_fingerprint(**reordered)


@pytest.mark.parametrize(
    "field",
    ["code_revision", "manifest_checksum", "seed", "config", "data_version", "prompt_ref"],
)
def test_every_field_change_changes_fingerprint(field: str) -> None:
    base = experiment_fingerprint(**_experiment_kwargs())
    changed = _experiment_kwargs()
    if field == "seed":
        changed[field] = 43
    elif field == "config":
        changed[field] = {"alpha": 0.5, "name": "ema"}
    else:
        changed[field] = f"{changed[field]}-v2"

    assert experiment_fingerprint(**changed) != base


def test_experiment_fingerprint_known_vector() -> None:
    # Pinned digest of the canonical payload, hashed independently of the implementation.
    assert experiment_fingerprint(**_experiment_kwargs()) == (
        "96b207ec830481be2fe0d0d14cb4b7855cc374f530999b61000524072c6a74d2"
    )


def test_prompt_fingerprint_known_vector() -> None:
    assert (
        prompt_fingerprint(
            text="analyze EUR/USD",
            params={"temperature": 0, "top_p": 1},
            model_version="gpt-x@2026-10",
        )
        == "05062a3dc62f99049326315ed07b679eea48a4d86dbbf8d7e6e21754398cb793"
    )


def test_prompt_fingerprint_changes_with_text_params_and_model() -> None:
    base = prompt_fingerprint(
        text="analyze EUR/USD",
        params={"temperature": 0},
        model_version="gpt-x@2026-10",
    )

    assert (
        prompt_fingerprint(
            text="analyze GBP/USD", params={"temperature": 0}, model_version="gpt-x@2026-10"
        )
        != base
    )
    assert (
        prompt_fingerprint(
            text="analyze EUR/USD", params={"temperature": 1}, model_version="gpt-x@2026-10"
        )
        != base
    )
    assert (
        prompt_fingerprint(
            text="analyze EUR/USD", params={"temperature": 0}, model_version="gpt-x@2026-11"
        )
        != base
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("code_revision", ""),
        ("manifest_checksum", ""),
        ("data_version", ""),
        ("prompt_ref", ""),
    ],
)
def test_experiment_fingerprint_rejects_blank_strings(field: str, value: str) -> None:
    kwargs = _experiment_kwargs()
    kwargs[field] = value

    with pytest.raises(ValueError, match="cannot be empty"):
        experiment_fingerprint(**kwargs)


def test_experiment_fingerprint_rejects_non_integer_seed() -> None:
    kwargs = _experiment_kwargs()
    kwargs["seed"] = "42"

    with pytest.raises(ValueError, match="seed"):
        experiment_fingerprint(**kwargs)


def test_experiment_fingerprint_rejects_boolean_seed() -> None:
    kwargs = _experiment_kwargs()
    kwargs["seed"] = True

    with pytest.raises(ValueError, match="seed"):
        experiment_fingerprint(**kwargs)


def test_experiment_fingerprint_rejects_unserializable_config() -> None:
    kwargs = _experiment_kwargs()
    kwargs["config"] = {"when": object()}

    with pytest.raises(ValueError, match="config"):
        experiment_fingerprint(**kwargs)


def test_prompt_fingerprint_rejects_blank_text_and_model() -> None:
    with pytest.raises(ValueError, match="text"):
        prompt_fingerprint(text="", params={}, model_version="gpt-x@2026-10")
    with pytest.raises(ValueError, match="model_version"):
        prompt_fingerprint(text="analyze", params={}, model_version="")


# --- ARES P4-1 BLOCK, Issue 1: non-finite floats must not hash silently ------
# NaN/Infinity serialise as non-standard JSON, so no other verifier could ever
# reproduce the payload - the identity would be unverifiable exactly when a
# quant config carries slippage=nan / std=inf.


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_experiment_fingerprint_rejects_non_finite_config_values(bad: float) -> None:
    kwargs = _experiment_kwargs()
    kwargs["config"] = {"slippage": bad}

    with pytest.raises(ValueError, match="config"):
        experiment_fingerprint(**kwargs)


def test_prompt_fingerprint_rejects_non_finite_params_values() -> None:
    with pytest.raises(ValueError, match="params"):
        prompt_fingerprint(text="t", params={"std": float("nan")}, model_version="m")


# --- ARES P4-1 BLOCK, Issue 2: non-string keys must not collide -------------
# json.dumps coerces keys to strings, so {"1": x} and {1: x} hashed to the
# SAME identity - two different experiments claiming to be one run.


@pytest.mark.parametrize("key", [1, True, 1.5])
def test_experiment_fingerprint_rejects_non_string_config_keys(key: object) -> None:
    kwargs = _experiment_kwargs()
    kwargs["config"] = {key: "x"}

    with pytest.raises(ValueError, match="config"):
        experiment_fingerprint(**kwargs)


def test_experiment_fingerprint_rejects_nested_non_string_keys() -> None:
    kwargs = _experiment_kwargs()
    kwargs["config"] = {"outer": {2: "y"}}

    with pytest.raises(ValueError, match="config"):
        experiment_fingerprint(**kwargs)


def test_prompt_fingerprint_rejects_nested_non_string_param_keys() -> None:
    with pytest.raises(ValueError, match="params"):
        prompt_fingerprint(text="t", params={"nested": {3: "z"}}, model_version="m")


def test_normal_nested_values_still_fingerprint() -> None:
    # Guard against over-rejection: int/float/None/bool *values* and lists are
    # valid JSON and must keep hashing.
    kwargs = _experiment_kwargs()
    kwargs["config"] = {"a": [1, 2.5, None, True], "b": {"c": "d"}}

    assert len(experiment_fingerprint(**kwargs)) == 64
