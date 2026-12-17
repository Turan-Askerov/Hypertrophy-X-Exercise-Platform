import pytest
from exercise_catalog import EXERCISE_POOL
from exercise_aliases import EXERCISE_ALIASES
from expert_system.core import normalize_gym_equipment
import main


def test_exercise_pool_integrity():
    """Egzersiz havuzunun temel alanlarının eksiksiz olduğunu doğrula."""
    assert len(EXERCISE_POOL) >= 60

    ids = set()
    for ex in EXERCISE_POOL:
        assert "id" in ex and ex["id"]
        assert "name" in ex and ex["name"]
        assert "muscle_group" in ex
        assert "analysis" in ex
        assert ex["id"] not in ids, f"Tekrarlanan exercise id: {ex['id']}"
        ids.add(ex["id"])


def test_row_machine_entry_and_aliases():
    """Göğüs destekli Row Machine kaydı, ekipman eşlemesi ve Seated Row ayrımını doğrula."""
    by_id = {ex["id"]: ex for ex in EXERCISE_POOL}
    assert "row-machine" in by_id
    row_machine = by_id["row-machine"]
    assert row_machine["name"] == "Row Machine"
    assert row_machine["muscle_group"] == "Back"
    assert row_machine["analysis"]["variation"] == "chest_supported_machine"
    assert row_machine["analysis"]["equipment"] == ["row_machine"]
    assert row_machine["analysis"]["fatigue_cost"] == "low"

    resolved_rm = main.resolve_exercise_metadata("row machine", "row machine")
    assert resolved_rm is not None and resolved_rm["id"] == "row-machine"

    resolved_csrm = main.resolve_exercise_metadata(
        "chest supported row machine", "chest supported row machine"
    )
    assert resolved_csrm is not None and resolved_csrm["id"] == "row-machine"

    resolved_cable = main.resolve_exercise_metadata("seated cable row", "seated cable row")
    assert resolved_cable is not None and resolved_cable["id"] == "seated-row"

    assert normalize_gym_equipment("row_machine") == "row_machine"
    assert normalize_gym_equipment("seated_row_machine") == "row_machine"


def test_exercise_aliases_resolve_valid():
    """Yaygın aliasların resolve_exercise_metadata ile doğru çözümlendiğini doğrula."""
    # Bench press alias testi
    resolved = main.resolve_exercise_metadata("dumbell bench press", "dumbell bench press")
    assert resolved is not None
    assert resolved["id"] == "dumbbell-bench-press"

    # Barfiks alias testi
    resolved_pullup = main.resolve_exercise_metadata("barfiks", "barfiks")
    assert resolved_pullup is not None
    assert resolved_pullup["id"] == "pull-ups-bw"


def test_api_exercises_endpoint(client):
    """GET /api/exercises uç noktasının doğru şemayı döndürdüğünü test et."""
    res = client.get("/api/exercises")
    assert res.status_code == 200
    data = res.json()
    assert "exercises" in data
    assert "muscle_groups" in data
    exercises = data["exercises"]
    assert isinstance(exercises, list)
    assert len(exercises) >= 60
    first = exercises[0]
    assert "id" in first
    assert "name" in first
    assert "muscle_group" in first
