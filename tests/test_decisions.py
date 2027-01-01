"""A manager can look back at each decision."""

from fpl.decisions import Decision, Decisions

FIRST, SECOND = Decision("No transfer", "Haaland", 60, "Safe"), Decision("Barry to Isak", "Isak", None, "")


def test_a_team_has_one_decision_for_each_gameweek(tmp_path):
    store = Decisions(tmp_path / "decisions.sqlite")
    store.save(1, 18, FIRST)
    store.save(1, 19, FIRST)
    store.save(1, 19, SECOND)
    store.save(2, 19, FIRST)

    assert Decisions(tmp_path / "decisions.sqlite").by_gameweek(1) == {18: FIRST, 19: SECOND}
