"""A visitor can look back at each decision."""

from fpl.decisions import Decision, Decisions


def test_decisions_are_separate_for_each_browser_and_team(tmp_path):
    first, second = Decision("No transfer", "Haaland", 60, "Safe"), Decision("Barry to Isak", "Isak", None, "")
    store = Decisions(tmp_path / "decisions.sqlite")
    store.save("mine", 1, 18, first)
    store.save("mine", 1, 19, second)
    store.save("mine", 2, 19, first)
    store.save("other", 1, 19, first)

    assert Decisions(tmp_path / "decisions.sqlite").by_gameweek("mine", 1) == {18: first, 19: second}
